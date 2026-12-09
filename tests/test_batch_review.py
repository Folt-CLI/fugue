import asyncio
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pygit2
import pytest
from test_continue_unit import NOW, ticket
from test_finding_units import commit

from fugue.core.agents import AgentRunner, Job, Prompts, Role
from fugue.core.github import Github
from fugue.core.gitops import Worktree
from fugue.core.reporting import Message, SilentReporter
from fugue.core.work.batch import Batch, BatchUnit, ReviewBatch
from fugue.core.work.config import WorkConfig
from fugue.core.work.size import Size
from fugue.core.work.unit.agents import Review
from fugue.core.work.unit.sdk_agents import PLAN_NAME, SdkUnitAgents
from fugue.models import FieldChange, PullRequest, ReviewThread, ThreadComment

CONFIG = WorkConfig()
BRANCH = "feature/batch"


class Reporter(SilentReporter):
    def __init__(self) -> None:
        self.warnings: list[str] = []

    async def report(self, event: object) -> None:
        if isinstance(event, Message) and event.level == "warning":
            self.warnings.append(event.text)


class BatchReview:
    def __init__(self, path: Path) -> None:
        repo = pygit2.init_repository(str(path), initial_head=BRANCH)
        commit(repo, "base.txt", "base\n", 1)
        self.base = str(repo.head.target)
        repo.references.create("refs/remotes/origin/develop", repo.head.target)
        commit(repo, "shared.py", "unit five\n", 5)
        commit(repo, "shared.py", "unit five\nunit six\n", 6)
        commit(repo, "context.py", "unit seven\n", 7)
        self.worktree = Worktree(
            path=path, branch=BRANCH, base="develop", new_branch=True, reused=False
        )
        self.pull = PullRequest(
            number=9,
            title="Batch",
            state="open",
            head=BRANCH,
            base="develop",
            sha=str(repo.head.target),
            updated_at=NOW,
            url="https://github.com/Folt-CLI/fugue/pull/9",
        )
        self.parent = ticket(402, "Feature").model_copy(
            update={"body": "## Solution\n\nUse batches."}
        )
        self.github = MagicMock(spec=Github)
        self.github.repository = SimpleNamespace(root=path)
        self.github.config = SimpleNamespace(project=1)
        self.github.slug = "Folt-CLI/fugue"
        self.set_status = AsyncMock(
            side_effect=lambda n, field, to: FieldChange(issue=n, field=field, value=to)
        )
        self.github.project = SimpleNamespace(set=self.set_status)
        self.github.artifact = SimpleNamespace(
            find=AsyncMock(side_effect=lambda n, name: SimpleNamespace(body=f"Plan for #{n}"))
        )
        self.github.review = SimpleNamespace(threads=AsyncMock(return_value=[]))
        self.run_job = AsyncMock(return_value="## Non-blocking\n")
        self.agents = SdkUnitAgents(
            MagicMock(spec=AgentRunner, run=self.run_job), Prompts(), self.github
        )
        self.reporter = Reporter()

    def run(
        self,
        sizes: Sequence[tuple[int, Size | None]] = ((5, Size.S), (6, Size.S), (7, Size.XS)),
        *,
        status: str = CONFIG.started_status,
    ) -> Review:
        batch = Batch(
            tuple(BatchUnit(ticket(n, "Feature"), status, size, True) for n, size in sizes),
            (),
            (),
        )
        return asyncio.run(
            ReviewBatch(self.github, self.reporter).perform(
                batch,
                agents=self.agents,
                parent=self.parent,
                pull=self.pull,
                worktree=self.worktree,
                base_head=self.base,
                field=CONFIG.status_field,
                review_status=CONFIG.review_status,
            )
        )

    def job(self) -> Job:
        (invocation,) = self.run_job.await_args_list
        job = invocation.args[0]
        assert isinstance(job, Job)
        return job

    def thread(self, path: str, body: str) -> None:
        self.github.review.threads.return_value = [
            ReviewThread(
                id="thread-1",
                path=path,
                line=1,
                resolved=False,
                comments=(ThreadComment(id=1, author="reviewer", body=body),),
            )
        ]


@pytest.fixture
def review(tmp_path: Path) -> BatchReview:
    return BatchReview(tmp_path)


def test_one_review_with_context(review: BatchReview) -> None:
    async def run(job: Job, reporter: SilentReporter) -> str:
        assert review.set_status.await_args_list == [
            call(n, CONFIG.status_field, CONFIG.review_status) for n in (5, 6, 7)
        ]
        return "## Non-blocking\n"

    review.run_job.side_effect = run
    assert review.run() == Review()
    job = review.job()
    assert job.role is Role.REVIEWER
    assert job.timeout == SdkUnitAgents.REVIEW_SECONDS
    assert "Units under review: #5, #6.\n" in job.input
    assert "Units shown as context: #7.\n" in job.input
    assert job.input.count("Use batches.") == 1
    assert job.input.index("#5: Ticket 5") < job.input.index("#6: Ticket 6")
    context = job.input[job.input.index("#7: Ticket 7") :]
    assert "Plan for #7" in context and "+unit seven" in context
    assert "context" in context.partition("\n")[0].lower()
    assert "+unit five" in job.input and "+unit six" in job.input
    assert job.servers[0].args[-6:] == ("--unit", "5", "--unit", "6", "--unit", "7")
    assert review.github.artifact.find.await_args_list == [call(n, PLAN_NAME) for n in (5, 6, 7)]


def test_xs_style_finding_non_blocking(review: BatchReview) -> None:
    bullet = "**Nit** (#7) `context.py:1`: fix spelling"
    review.run_job.return_value = f"## Non-blocking\n- {bullet}"
    assert review.run() == Review(non_blocking=(bullet,))


def test_xs_severe_finding_blocks(review: BatchReview) -> None:
    review.thread("context.py", "**Blocking** (#7): closes the wrong ticket")
    (finding,) = review.run().blocking
    assert "**Blocking** (#7): closes the wrong ticket" in finding
    assert "Units reviewed before: #7.\n" in review.job().input


def test_repeat_review_applies_only_to_units_with_earlier_findings(review: BatchReview) -> None:
    review.thread("shared.py", "**Blocking** (#5): earlier finding")

    review.run()

    job = review.job()
    assert "Units under review: #5, #6.\n" in job.input
    assert "Units reviewed before: #5.\n" in job.input
    assert "Apply this rule only to units listed under" in job.instructions
    assert "Give every other unit under review a full first review." in job.instructions


def test_xs_only_not_reviewed(review: BatchReview) -> None:
    assert review.run(((7, Size.XS), (8, Size.XS))) == Review()
    review.run_job.assert_not_awaited()
    review.set_status.assert_not_awaited()


def test_reviewer_prompt_context_rule(review: BatchReview) -> None:
    review.run()
    instructions = review.job().instructions
    assert "Units shown as context" in instructions
    assert "a finding in a context unit's code is non-blocking" in instructions.lower()
    assert "lose data, open a security hole, or merge or close the wrong thing" in instructions


def test_missing_size_reviewed(review: BatchReview) -> None:
    review.run(((5, None), (6, Size.S)))
    assert "Units under review: #5, #6.\n" in review.job().input
    assert "Units shown as context:" not in review.job().input


def test_old_conversation_once(review: BatchReview) -> None:
    review.thread("shared.py", "**Blocking**: old finding")
    assert review.run().blocking == (
        "[conversation thread-1] shared.py:1\n  reviewer: **Blocking**: old finding",
    )
    assert "Units reviewed before:" not in review.job().input


def test_s4_again(review: BatchReview) -> None:
    review.run(status=CONFIG.review_status)
    review.job()
    assert review.set_status.await_args_list == [
        call(n, CONFIG.status_field, CONFIG.review_status) for n in (5, 6, 7)
    ]


def test_no_project_warns(review: BatchReview) -> None:
    review.github.config.project = None
    review.run()
    review.job()
    review.set_status.assert_not_awaited()
    assert len(review.reporter.warnings) == 3
    assert all("No project is set" in warning for warning in review.reporter.warnings)


def test_diff_cut_applies_across_units(
    review: BatchReview, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(SdkUnitAgents, "LONGEST_DIFF", 250)
    review.run()
    text = review.job().input
    assert "+unit five" in text
    assert "+unit seven" not in text
    assert "## Changes (shown as context)" in text
    assert "the diff is cut: read the rest with git." in text


def test_findings_by_unit(review: BatchReview) -> None:
    review.thread("shared.py", "**Blocking** (#6): a finding")
    result = review.run()
    (finding,) = result.blocking
    assert result.by_unit == {6: (finding,)}


def test_old_conversation_latest_unit(review: BatchReview) -> None:
    review.thread("shared.py", "**Blocking**: old finding")
    result = review.run()
    (finding,) = result.blocking
    assert result.by_unit == {6: (finding,)}
