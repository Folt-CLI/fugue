import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from test_build_batch import BRANCH, CONFIG, NUMBERS, BatchBuild
from test_continue_unit import NOW, Developer, commit_file

from fugue.core.flow.records import RunReporter
from fugue.core.gitops import CommitInfo
from fugue.core.reporting import Answer, Reporter, SilentReporter
from fugue.core.work.batch import FixBatch
from fugue.core.work.size import Size
from fugue.core.work.unit.agents import Review
from fugue.errors import AgentError, FlowError, FlowStopped, GitHubError
from fugue.models import Check, ChecksResult, FieldChange, PullRequest


class BatchFix(BatchBuild):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.commit_units(*NUMBERS)
        self.pushed = str(self.repo.head.target)
        self.repo.references["refs/remotes/origin/" + BRANCH].set_target(self.pushed)
        self.pull = PullRequest(
            number=9,
            title="Batch",
            state="open",
            head=BRANCH,
            base="develop",
            sha=self.pushed,
            updated_at=NOW,
            url="https://github.com/Folt-CLI/fugue/pull/9",
        )
        self.developer = Developer(fix="yes")

    def fix(
        self,
        *,
        review: Review | None = None,
        checks: ChecksResult | None = None,
        reporter: Reporter | None = None,
    ) -> dict[int, list[CommitInfo]]:
        return asyncio.run(
            FixBatch(self.github, reporter or self.developer).perform(
                self.batch,
                agents=self.agents,
                parent=self.parent,
                worktree=self.worktree,
                pull=self.pull,
                base_head=self.base,
                field=CONFIG.status_field,
                started_status=CONFIG.started_status,
                review=review,
                checks=checks,
            )
        )

    def commit_message(self, message: str) -> str:
        self.repo.index.read()
        return super().commit_message(message)

    def commit_fix(self, *numbers: int) -> str:
        for n in numbers:
            commit_file(self.worktree.path, f"fix-{n}-{self.run_job.await_count}.txt", n, "Feature")
        return "Fixed units"


@pytest.fixture
def batch_fix(tmp_path: Path) -> BatchFix:
    return BatchFix(tmp_path)


FINDINGS = Review(
    blocking=("First for 5", "Second for 5", "Finding for 7"),
    by_unit={7: ("Finding for 7",), 5: ("First for 5", "Second for 5")},
    non_blocking=("Nit for 7",),
)


def test_findings_fixed_unit_by_unit(batch_fix: BatchFix) -> None:
    batch_fix.run_job.side_effect = lambda *_: batch_fix.commit_fix(5, 7)
    result = batch_fix.fix(review=FINDINGS)

    batch_fix.run_job.assert_awaited_once()
    feedback = batch_fix.job().input
    expected = (
        "## Findings on #5: Ticket 5\n\nFirst for 5\n\nSecond for 5\n\n"
        "## Findings on #7: Ticket 7\n\nFinding for 7\n\n"
        "Also fix these non-blocking points:\n- Nit for 7"
    )
    assert expected in feedback
    assert "in this order: #5, #7." in feedback
    assert "## Findings on #6" not in feedback
    assert batch_fix.set_status.await_args_list == [
        call(n, CONFIG.status_field, CONFIG.started_status) for n in (5, 7)
    ]
    assert [result[n][-1].subject for n in (5, 7)] == [
        f"Feature[#{n}]: add fix-{n}-1.txt" for n in (5, 7)
    ]
    assert len(result[6]) == 1


def test_auto_still_asks(batch_fix: BatchFix) -> None:
    inner = MagicMock(spec=SilentReporter)
    inner.ask.return_value = Answer(values=("yes",))
    reporter = RunReporter(inner, run_id="test", flow="run", record=None, auto=True)

    batch_fix.fix(review=FINDINGS, reporter=reporter)

    inner.ask.assert_awaited_once()
    asked = inner.ask.await_args.args[0]
    assert asked.text.endswith("Continue with fixing?")
    assert not asked.tags


def test_no_stops_and_keeps_commits(batch_fix: BatchFix) -> None:
    batch_fix.developer.fix = "no"

    with pytest.raises(FlowStopped):
        batch_fix.fix(review=FINDINGS)

    batch_fix.set_status.assert_not_awaited()
    batch_fix.run_job.assert_not_awaited()
    assert str(batch_fix.repo.head.target) == batch_fix.pushed


def test_failed_checks_one_block(batch_fix: BatchFix) -> None:
    checks = ChecksResult(
        checks=tuple(
            Check(name=name, status="completed", conclusion="failure", id=n, url=f"log-{n}")
            for n, name in enumerate(("Lint", "Tests"), start=1)
        )
    )
    log = AsyncMock(side_effect=lambda n: f"excerpt {n}")
    batch_fix.github.pr = SimpleNamespace(check_log=log)
    batch_fix.run_job.side_effect = lambda *_: batch_fix.commit_fix(5, 6)

    result = batch_fix.fix(checks=checks)

    batch_fix.run_job.assert_awaited_once()
    assert (
        batch_fix.developer.asked[0].text == "The checks failed: Lint, Tests. Continue with fixing?"
    )
    assert (
        "## Lint: failure\nlog-1\n\n```\nexcerpt 1\n```\n\n"
        "## Tests: failure\nlog-2\n\n```\nexcerpt 2\n```"
    ) in batch_fix.job().input
    assert batch_fix.set_status.await_args_list == [
        call(n, CONFIG.status_field, CONFIG.started_status) for n in NUMBERS
    ]
    assert [result[n][-1].subject for n in (5, 6)] == [
        f"Feature[#{n}]: add fix-{n}-1.txt" for n in (5, 6)
    ]


def test_unavailable_check_log_keeps_fix_feedback(batch_fix: BatchFix) -> None:
    checks = ChecksResult(
        checks=(
            Check(name="Tests", status="completed", conclusion="failure", id=1, url="tests-url"),
            Check(name="App", status="completed", conclusion="failure", id=2, url="app-url"),
        )
    )
    batch_fix.github.pr = SimpleNamespace(
        check_log=AsyncMock(side_effect=["test excerpt", GitHubError("HTTP 404")])
    )
    batch_fix.run_job.side_effect = lambda *_: batch_fix.commit_fix(5)

    batch_fix.fix(checks=checks)

    (question,) = batch_fix.developer.asked
    assert question.text == "The checks failed: Tests, App. Continue with fixing?"
    assert "## Tests: failure\ntests-url\n\n```\ntest excerpt\n```" in question.body
    assert "## App: failure\napp-url\n\nLog unavailable." in question.body
    assert question.body in batch_fix.job().input


def test_third_round_asked(batch_fix: BatchFix) -> None:
    batch_fix.run_job.side_effect = lambda *_: batch_fix.commit_fix(5, 7)
    for _ in range(3):
        batch_fix.fix(review=FINDINGS)
    assert len(batch_fix.developer.asked) == batch_fix.run_job.await_count == 3


def test_note_reaches_agent(batch_fix: BatchFix) -> None:
    reporter = MagicMock(spec=SilentReporter)
    reporter.ask.return_value = Answer(values=("check the cap",), other=True)
    batch_fix.fix(review=FINDINGS, reporter=reporter)
    feedback, _, _ = batch_fix.job().input.partition("\n\nThe findings are conversations")
    assert feedback.endswith("Note from the developer: check the cap")


def test_xs_finding_sent_back(batch_fix: BatchFix) -> None:
    first, second, last = batch_fix.batch.units
    batch_fix.batch = replace(batch_fix.batch, units=(first, second, replace(last, size=Size.XS)))
    batch_fix.fix(review=Review(blocking=("Loses data",), by_unit={7: ("Loses data",)}))
    assert "## Findings on #7: Ticket 7\n\nLoses data" in batch_fix.job().input
    batch_fix.set_status.assert_awaited_once_with(7, CONFIG.status_field, CONFIG.started_status)


def test_commit_retry_after_fix(batch_fix: BatchFix) -> None:
    def run(*_: object) -> str:
        if batch_fix.run_job.await_count == 1:
            batch_fix.commit_message("Untagged fix")
        else:
            batch_fix.repo.amend_commit(
                batch_fix.repo.head.target,
                "HEAD",
                message="Feature[#5]: Fix the unit\n\nSummary: Address feedback",
            )
        return "Fixed"

    batch_fix.run_job.side_effect = run
    result = batch_fix.fix(review=FINDINGS)
    assert batch_fix.run_job.await_count == 2
    assert f"Batch starting commit: `{batch_fix.pushed}`" in batch_fix.job(1).input
    assert "Untagged fix` has no unit tag" in batch_fix.job(1).input
    assert result[5][-1].subject == "Feature[#5]: Fix the unit"


def test_third_commit_failure_keeps_commits(batch_fix: BatchFix) -> None:
    batch_fix.run_job.side_effect = lambda *_: batch_fix.commit_message("Untagged fix")
    with pytest.raises(FlowError, match="still wrong after 3 tries"):
        batch_fix.fix(review=FINDINGS)
    assert batch_fix.run_job.await_count == 3
    assert len(list(batch_fix.repo.walk(batch_fix.repo.head.target))) == 8
    assert (
        str(batch_fix.repo.references["refs/remotes/origin/" + BRANCH].target) == batch_fix.pushed
    )


def test_status_failure_runs_no_agent(batch_fix: BatchFix) -> None:
    batch_fix.set_status.side_effect = [
        FieldChange(issue=5, field=CONFIG.status_field, value=CONFIG.started_status),
        GitHubError("Cannot move #7"),
    ]
    with pytest.raises(GitHubError, match="Cannot move #7"):
        batch_fix.fix(review=FINDINGS)
    batch_fix.run_job.assert_not_awaited()


def test_agent_error_keeps_commits(batch_fix: BatchFix) -> None:
    def run(*_: object) -> str:
        batch_fix.commit_fix(5)
        raise AgentError("Timed out")

    batch_fix.run_job.side_effect = run
    with pytest.raises(AgentError, match="Timed out"):
        batch_fix.fix(review=FINDINGS)
    assert str(batch_fix.repo.head.target) != batch_fix.pushed
    assert (
        str(batch_fix.repo.references["refs/remotes/origin/" + BRANCH].target) == batch_fix.pushed
    )


@pytest.mark.parametrize("both", [False, True])
def test_exactly_one_fix_input(batch_fix: BatchFix, both: bool) -> None:
    with pytest.raises(ValueError, match="exactly one"):
        batch_fix.fix(review=FINDINGS if both else None, checks=ChecksResult() if both else None)
    assert not batch_fix.developer.asked
    batch_fix.run_job.assert_not_awaited()
