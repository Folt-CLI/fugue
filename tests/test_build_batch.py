import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pygit2
import pytest
from test_continue_unit import NOW, commit_file, ticket

from fugue.core.agents import Access, AgentRunner, Job, Prompts, Role
from fugue.core.agents.prompts import ROOT
from fugue.core.agents.toolsets import PullTools
from fugue.core.github import Github
from fugue.core.gitops import CommitInfo, Commits, Worktree
from fugue.core.reporting import SilentReporter
from fugue.core.work.batch import Batch, BatchUnit, BuildBatch
from fugue.core.work.config import WorkConfig
from fugue.core.work.size import Size
from fugue.core.work.unit.sdk_agents import PLAN_NAME, SdkUnitAgents
from fugue.errors import AgentError, FlowError, GitHubError
from fugue.models import FieldChange, PullRequest

CONFIG = WorkConfig()
BRANCH = "feature/batch"
NUMBERS = (5, 6, 7)


class BatchBuild:
    def __init__(self, path: Path) -> None:
        self.repo = pygit2.init_repository(str(path), initial_head=BRANCH)
        self.author = pygit2.Signature("Developer", "developer@example.com")
        self.root = self.repo.create_commit(
            "HEAD", self.author, self.author, "Initial commit", self.repo.index.write_tree(), []
        )
        self.base = commit_file(path, "base.txt", 1, "Feature")
        self.repo.references.create("refs/remotes/origin/" + BRANCH, self.repo.head.target)
        self.worktree = Worktree(
            path=path, branch=BRANCH, base="develop", new_branch=True, reused=False
        )
        self.parent = ticket(402, "Feature")
        units = tuple(
            BatchUnit(
                ticket(n, "Task").model_copy(update={"body": f"Work for #{n}"}),
                CONFIG.review_status if n == 6 else CONFIG.started_status,
                Size.S,
                n != 7,
            )
            for n in NUMBERS
        )
        self.batch = Batch(units, (), ())
        self.github = MagicMock(spec=Github)
        self.github.repository = SimpleNamespace(root=path)
        self.github.config = SimpleNamespace(project=1)
        self.github.slug = "Folt-CLI/fugue"
        self.set_status = AsyncMock(
            side_effect=lambda n, field, to: FieldChange(issue=n, field=field, value=to)
        )
        self.github.project = SimpleNamespace(set=self.set_status)
        self.find_plan = AsyncMock(
            side_effect=lambda n, name: SimpleNamespace(body=f"Plan for #{n}")
        )
        self.github.artifact = SimpleNamespace(find=self.find_plan)
        self.run_job = AsyncMock(side_effect=lambda *_: self.commit_units(*NUMBERS))
        self.agents = SdkUnitAgents(
            MagicMock(spec=AgentRunner, run=self.run_job), Prompts(), self.github
        )
        self.action = BuildBatch(self.github, SilentReporter())

    def commit_units(self, *numbers: int) -> str:
        for n in numbers:
            commit_file(self.worktree.path, f"unit-{n}.txt", n, "Feature")
        return "Implemented units"

    def commit_message(self, message: str) -> str:
        return str(
            self.repo.create_commit(
                "HEAD",
                self.author,
                self.author,
                message,
                self.repo.index.write_tree(),
                [self.repo.head.target],
            )
        )

    def run(self, pull: PullRequest | None = None) -> dict[int, list[CommitInfo]]:
        return asyncio.run(
            self.action.perform(
                self.batch,
                agents=self.agents,
                parent=self.parent,
                worktree=self.worktree,
                pull=pull,
                base_head=self.base,
                field=CONFIG.status_field,
                started_status=CONFIG.started_status,
            )
        )

    def job(self, index: int = 0) -> Job:
        job = self.run_job.await_args_list[index].args[0]
        assert isinstance(job, Job)
        return job


@pytest.fixture
def build(tmp_path: Path) -> BatchBuild:
    return BatchBuild(tmp_path)


def test_three_units_commit_in_order(build: BatchBuild) -> None:
    result = build.run()

    build.run_job.assert_awaited_once()
    job = build.job()
    assert job.name == "implementation #5, #6, #7"
    assert job.role is Role.IMPLEMENTATION
    assert job.access is Access.WORKTREE
    assert job.cwd == build.worktree.path
    assert job.writable == Commits(job.cwd).writable_git_paths(BRANCH)
    assert job.timeout == SdkUnitAgents.IMPLEMENT_SECONDS * 3
    assert job.max_turns is None
    assert job.servers == ()
    assert f"`{BRANCH}`" in job.input.splitlines()[0]
    assert "#5, #6, #7" in job.input.splitlines()[0]
    positions = [
        job.input.index(content)
        for n in NUMBERS
        for content in (f"# Ticket #{n}", f"Work for #{n}", f"Plan for #{n}", f"`Feature[#{n}]: `")
    ]
    assert positions == sorted(positions)
    assert build.find_plan.await_args_list == [call(n, PLAN_NAME) for n in NUMBERS]
    assert tuple(result) == NUMBERS
    assert [commit.subject for commit in asyncio.run(Commits(job.cwd).since(build.base))] == [
        f"Feature[#{n}]: add unit-{n}.txt" for n in NUMBERS
    ]
    assert [len(result[n]) for n in NUMBERS] == [1, 1, 1]


def test_missing_unit_sent_back(build: BatchBuild) -> None:
    pull = PullRequest(
        number=9,
        title="Batch",
        state="open",
        head=BRANCH,
        base="develop",
        sha=build.base,
        updated_at=NOW,
        url="https://github.com/Folt-CLI/fugue/pull/9",
    )

    async def run(job: Job, reporter: SilentReporter) -> str:
        return build.commit_units(5, 7) if build.run_job.await_count == 1 else build.commit_units(6)

    build.run_job.side_effect = run
    assert tuple(build.run(pull)) == NUMBERS
    assert build.run_job.await_count == 2
    job = build.job(1)
    assert "# Fix this" in job.input
    assert "Fix the commits (amend or reword them, they are not pushed):" in job.input
    assert "#6: no commit starts with `Feature[#6]: `" in job.input
    assert "pull request #9" in job.input
    assert job.servers == (PullTools.server(job.cwd, 9, reviewer=False),)


def test_failure_count_starts_over(build: BatchBuild) -> None:
    leftover = build.worktree.path / "leftover.txt"

    async def run(job: Job, reporter: SilentReporter) -> str:
        match build.run_job.await_count:
            case 1:
                return build.commit_units(5, 7)
            case 2:
                return build.commit_units(6)
            case 3 | 4:
                leftover.write_text("leftover", encoding="utf-8")
            case 5:
                leftover.unlink()
        return "Checked units"

    build.run_job.side_effect = run
    assert tuple(build.run()) == NUMBERS
    assert tuple(build.run()) == NUMBERS
    assert build.run_job.await_count == 5


def test_third_failure_stops_and_keeps_commits(
    build: BatchBuild, monkeypatch: pytest.MonkeyPatch
) -> None:
    push = AsyncMock()
    monkeypatch.setattr(Commits, "push", push)

    async def run(job: Job, reporter: SilentReporter) -> str:
        if build.run_job.await_count == 1:
            return build.commit_units(5)
        return "No further commits"

    build.run_job.side_effect = run
    with pytest.raises(FlowError, match=r"still wrong after 3 tries: #6: no commit"):
        build.run()

    assert build.run_job.await_count == 3
    commits = asyncio.run(Commits(build.worktree.path).since(build.base))
    assert [commit.subject for commit in commits] == ["Feature[#5]: add unit-5.txt"]
    assert str(build.repo.references["refs/remotes/origin/" + BRANCH].target) == build.base
    push.assert_not_awaited()


def test_continued_s4_back_to_s3(build: BatchBuild) -> None:
    async def run(job: Job, reporter: SilentReporter) -> str:
        assert build.set_status.await_args_list == [
            call(n, CONFIG.status_field, CONFIG.started_status) for n in NUMBERS
        ]
        return build.commit_units(*NUMBERS)

    build.run_job.side_effect = run
    build.run()


def test_leftover_file_fails(build: BatchBuild) -> None:
    leftover = build.worktree.path / "leftover.txt"

    async def run(job: Job, reporter: SilentReporter) -> str:
        if build.run_job.await_count == 1:
            leftover.write_text("leftover", encoding="utf-8")
            return build.commit_units(*NUMBERS)
        leftover.unlink()
        return "Removed leftover"

    build.run_job.side_effect = run
    build.run()
    assert build.run_job.await_count == 2
    assert "These files are uncommitted: leftover.txt" in build.job(1).input


@pytest.mark.parametrize(
    ("subject", "problem"),
    [
        ("Feature[#8]: Outside the batch", "is outside the batch"),
        ("Missing the tag", "has no unit tag"),
    ],
)
def test_foreign_tag_fails(build: BatchBuild, subject: str, problem: str) -> None:
    async def run(job: Job, reporter: SilentReporter) -> str:
        if build.run_job.await_count == 1:
            build.commit_units(*NUMBERS)
            build.commit_message(f"{subject}\n\nSummary: Extra commit")
        return "Extra commit"

    build.run_job.side_effect = run
    with pytest.raises(FlowError, match=problem):
        build.run()
    assert subject in build.job(1).input


def test_invalid_commit_message_fails(build: BatchBuild) -> None:
    async def run(job: Job, reporter: SilentReporter) -> str:
        if build.run_job.await_count == 1:
            build.commit_units(*NUMBERS)
            build.commit_message("Bug[#6]: Wrong tag and missing body")
        return "Extra commit"

    build.run_job.side_effect = run
    with pytest.raises(FlowError, match=r"#6: .*the subject must start"):
        build.run()
    assert "the body must have a Summary:" in build.job(1).input


def test_retry_can_reword_rejected_batch_commit(build: BatchBuild) -> None:
    starting_commit = commit_file(build.worktree.path, "continued.txt", 5, "Feature")
    valid_commits: list[str] = []

    async def run(job: Job, reporter: SilentReporter) -> str:
        if build.run_job.await_count == 1:
            valid_commits.extend(
                commit_file(build.worktree.path, f"unit-{n}.txt", n, "Feature") for n in (5, 7)
            )
            commit_file(build.worktree.path, "unit-6.txt", 6, "Bug")
            return "Implemented units"

        rejected = build.repo.head.target
        assert f"Batch starting commit: `{starting_commit}`" in job.input
        assert f"#6: {str(rejected)[:7]}: the subject must start with `Feature[#6]: `" in job.input
        assert (
            "This is an exception to the rule against amending earlier commits" in job.instructions
        )
        assert "Preserve the batch starting commit and its ancestors" in job.instructions
        build.repo.amend_commit(
            rejected, "HEAD", message="Feature[#6]: add unit-6.txt\n\nSummary: Add the unit's file."
        )
        return "Reworded the rejected commit"

    build.run_job.side_effect = run
    result = build.run()

    assert build.run_job.await_count == 2
    assert [commit.sha for commit in result[5]] == [starting_commit, valid_commits[0]]
    assert [commit.sha for commit in result[7]] == valid_commits[1:]
    assert [commit.subject for commit in result[6]] == ["Feature[#6]: add unit-6.txt"]
    assert (build.worktree.path / "unit-6.txt").read_text(encoding="utf-8") == "unit-6.txt\n"


def test_rewritten_history_stops(build: BatchBuild) -> None:
    async def run(job: Job, reporter: SilentReporter) -> str:
        build.repo.head.set_target(build.root)
        return "Moved branch"

    build.run_job.side_effect = run
    with pytest.raises(FlowError, match="the history before this run was rewritten"):
        build.run()
    build.run_job.assert_awaited_once()


def test_missing_plan_stops(build: BatchBuild) -> None:
    build.find_plan.side_effect = [SimpleNamespace(body="Plan for #5"), None]
    with pytest.raises(FlowError, match=r"#6 has no plan.md"):
        build.run()
    build.run_job.assert_not_awaited()


def test_status_move_failure_builds_nothing(build: BatchBuild) -> None:
    build.set_status.side_effect = [
        FieldChange(issue=5, field=CONFIG.status_field, value=CONFIG.started_status),
        GitHubError("Cannot move #6"),
    ]
    with pytest.raises(GitHubError, match="Cannot move #6"):
        build.run()
    assert build.set_status.await_args_list == [
        call(n, CONFIG.status_field, CONFIG.started_status) for n in (5, 6)
    ]
    build.run_job.assert_not_awaited()
    assert str(build.repo.head.target) == build.base


def test_agent_error_keeps_commits(build: BatchBuild) -> None:
    async def run(job: Job, reporter: SilentReporter) -> str:
        build.commit_units(5)
        raise AgentError("Timed out")

    build.run_job.side_effect = run
    with pytest.raises(AgentError, match="Timed out"):
        build.run()
    commits = asyncio.run(Commits(build.worktree.path).since(build.base))
    assert [commit.subject for commit in commits] == ["Feature[#5]: add unit-5.txt"]
    assert str(build.repo.references["refs/remotes/origin/" + BRANCH].target) == build.base
    build.run_job.assert_awaited_once()


def test_instructions_describe_batch(build: BatchBuild) -> None:
    build.run()
    prompt = ROOT / "agents" / "implementation-batch.md"
    assert prompt.read_text(encoding="utf-8").rstrip() in build.job().instructions
