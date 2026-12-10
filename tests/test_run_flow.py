import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, MagicMock, call

import pygit2
import pytest
from test_continue_unit import NOW, commit_file, ticket
from test_delivery_flow import Developer
from typer.testing import CliRunner

from fugue.cli.app import app
from fugue.core.flow import LockBranch, Naming, PrepareBranch
from fugue.core.github import Github
from fugue.core.github.pulls import PullRequests
from fugue.core.gitops import BranchLock, Commits, Repository, Worktree
from fugue.core.gitops.lock import LockHolder
from fugue.core.reporting import Reporter
from fugue.core.work import RunFlow, Work, WorkConfig, WorkResult
from fugue.core.work.batch import Batch
from fugue.core.work.unit.agents import Review, UnsetAgents
from fugue.errors import FlowError, FlowStopped, GitHubError
from fugue.models import Check, FieldChange, ProjectItem, PullRequest, Ticket

M = 402
UNITS = (5, 6, 7, 8, 9, 10)


class Agents(UnsetAgents):
    def __init__(self) -> None:
        self.plans = AsyncMock(side_effect=self.make_plans)
        self.reviews: list[tuple[str, str]] = []
        self.review_result = Review()

    @staticmethod
    def make_plans(batch: Batch) -> dict[int, str]:
        return {
            unit.ticket.number: f"Plan for #{unit.ticket.number}"
            for unit in batch.units
            if not unit.continued
        }

    async def plan_batch(
        self, batch: Batch, parent: Ticket, worktree: Worktree, reporter: Reporter
    ) -> dict[int, str]:
        return cast(dict[int, str], await self.plans(batch))

    async def implement_batch(
        self,
        batch: Batch,
        parent: Ticket,
        worktree: Worktree,
        pull: PullRequest | None,
        feedback: str,
        reporter: Reporter,
    ) -> str:
        for unit in batch.units:
            number = unit.ticket.number
            file = f"unit-{number}.txt"
            if not (worktree.path / file).exists():
                commit_file(worktree.path, file, number, "Feature")
        if "The checks failed" in feedback:
            commit_file(worktree.path, "fix.txt", batch.units[0].ticket.number, "Feature")
        return "Implemented"

    async def review_batch(
        self,
        batch: Batch,
        parent: Ticket,
        pull: PullRequest,
        worktree: Worktree,
        base_head: str,
        reporter: Reporter,
    ) -> Review:
        self.reviews.append((base_head, await Commits(worktree.path).head()))
        return self.review_result


class Runner:
    def __init__(self, path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.config = WorkConfig(base_branch="develop", record_runs=False, ci_grace=0)
        self.parent = ticket(M, "Feature")
        self.branch = Naming(self.config.slug_length).branch(self.parent)
        self.repo = pygit2.init_repository(str(path), initial_head=self.branch)
        author = pygit2.Signature("Developer", "developer@example.com")
        self.base = str(
            self.repo.create_commit(
                "HEAD", author, author, "Initial commit", self.repo.index.write_tree(), []
            )
        )
        self.repo.references.create("refs/remotes/origin/develop", self.repo.head.target)
        self.worktree = Worktree(
            path=path, branch=self.branch, base="develop", new_branch=True, reused=False
        )
        self.units = [ticket(n, "Task") for n in UNITS[:3]]
        self.blockers: dict[int, list[Ticket]] = {}
        self.status = dict.fromkeys(UNITS, self.config.todo_status)
        self.status[M] = self.config.ready_status
        self.saved_plans: dict[int, str] = {}
        self.pull: PullRequest | None = None
        self.github = MagicMock(spec=Github)
        self.github.repository = Repository(root=path, owner="Folt-CLI", name="fugue")
        self.github.slug = self.github.repository.slug
        self.github.config = SimpleNamespace(
            project=2, token=SimpleNamespace(get_secret_value=lambda: "token")
        )
        self.github.issue = SimpleNamespace(
            get=AsyncMock(side_effect=self.get_ticket),
            parent=AsyncMock(side_effect=lambda _: self.parent),
            sub_issues=AsyncMock(side_effect=lambda number, *, limit: self.units),
            blocked_by=AsyncMock(side_effect=lambda number: self.blockers.get(number, [])),
            close=AsyncMock(),
        )
        self.github.project = SimpleNamespace(
            item=AsyncMock(side_effect=self.item),
            details=AsyncMock(side_effect=self.item),
            set=AsyncMock(side_effect=self.set_status),
        )
        self.github.artifact = SimpleNamespace(put=AsyncMock(side_effect=self.save_plan))
        self.pr = MagicMock(spec=PullRequests)
        self.github.pr = self.pr
        self.pr.for_branch.side_effect = lambda _: self.pull
        self.pr.create.side_effect = self.create_pull
        self.pr.edit.side_effect = self.edit_pull
        self.pr.link_issue.return_value = True
        self.pr.checks.return_value = []
        self.prepare = AsyncMock(return_value=self.worktree)
        self.push = AsyncMock(side_effect=self.push_branch)
        monkeypatch.setattr(PrepareBranch, "perform", self.prepare)
        monkeypatch.setattr(Commits, "push", self.push)
        self.agents = Agents()

    def get_ticket(self, number: int) -> Ticket:
        if number == M:
            return self.parent
        return next(unit for unit in self.units if unit.number == number)

    def item(self, number: int, *, columns: tuple[str, ...] = ("Status", "Size")) -> ProjectItem:
        fields = {"Status": self.status[number], "Size": "S"}
        return ProjectItem(
            id=number,
            kind="issue",
            number=number,
            title=self.get_ticket(number).title,
            fields={column: fields[column] for column in columns},
        )

    def set_status(self, number: int, field: str, value: str) -> FieldChange:
        self.status[number] = value
        return FieldChange(issue=number, field=field, value=value)

    def save_plan(self, number: int, name: str, body: str, *, type: str) -> None:
        self.saved_plans[number] = body

    def push_branch(self, branch: str) -> None:
        self.repo.references.create(
            f"refs/remotes/origin/{branch}", self.repo.head.target, force=True
        )

    def create_pull(self, title: str, body: str, *, head: str, base: str) -> PullRequest:
        self.pull = PullRequest(
            number=11,
            title=title,
            body=body,
            state="open",
            head=head,
            base=base,
            sha=str(self.repo.head.target),
            updated_at=NOW,
            url="https://github.com/Folt-CLI/fugue/pull/11",
        )
        return self.pull

    def edit_pull(self, number: int, *, body: str) -> PullRequest:
        assert self.pull is not None and number == self.pull.number
        self.pull = self.pull.model_copy(update={"body": body})
        return self.pull

    @property
    def lock(self) -> BranchLock:
        return BranchLock(self.github.repository, self.branch)

    def run(
        self, developer: Developer | None = None, *, number: int = M, auto: bool = False
    ) -> WorkResult:
        config = self.config.model_copy(update={"auto": auto})
        return asyncio.run(
            RunFlow(self.github, config, self.agents).run(number, developer or Developer())
        )

    def assert_no_writes(self) -> None:
        self.github.project.set.assert_not_awaited()
        self.github.artifact.put.assert_not_awaited()
        self.prepare.assert_not_awaited()
        self.push.assert_not_awaited()

    def assert_no_lock_taken(self) -> None:
        assert not (self.github.repository.shared_git_dir / "fugue" / "locks").exists()

    def commit_unit(self, number: int) -> str:
        return commit_file(self.worktree.path, f"unit-{number}.txt", number, "Feature")


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Runner:
    return Runner(tmp_path, monkeypatch)


def test_unit_refused_names_m(runner: Runner) -> None:
    with pytest.raises(FlowError, match=rf"#5 is a unit of Feature #{M}"):
        runner.run(number=5)

    runner.assert_no_lock_taken()
    runner.assert_no_writes()


def test_run_command_refuses_unit(runner: Runner, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [name for name in os.environ if name.startswith("FUGUE_")]:
        monkeypatch.delenv(name)
    monkeypatch.chdir(runner.worktree.path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(runner.worktree.path))
    monkeypatch.setenv("GITHUB_TOKEN", "token")
    monkeypatch.setenv("FUGUE_WORK_RECORD_RUNS", "false")
    monkeypatch.setattr("fugue.cli.commands.run.Github", lambda config: runner.github)

    result = CliRunner().invoke(app, ["run", "5", "--auto"])

    assert result.exit_code != 0
    assert f"#5 is a unit of Feature #{M}" in result.output


def test_no_units_refused(runner: Runner) -> None:
    runner.units.clear()
    runner.status[M] = runner.config.todo_status

    with pytest.raises(FlowError, match=rf"run `fugue work {M}` first"):
        runner.run()

    runner.github.project.item.assert_not_awaited()
    runner.assert_no_lock_taken()
    runner.assert_no_writes()


def test_all_done_nothing_to_run(runner: Runner) -> None:
    for unit in runner.units:
        runner.status[unit.number] = runner.config.done_status
    developer = Developer()

    runner.run(developer)

    assert f"Nothing to run: every unit of #{M} is done" in developer.messages
    assert runner.lock.holder() is None
    runner.assert_no_writes()


def test_lock_held_during_run(runner: Runner) -> None:
    async def plan(batch: Batch) -> dict[int, str]:
        with pytest.raises(FlowError, match="being worked by run"):
            await LockBranch(runner.github, Developer()).perform(runner.branch, run_id="other")
        with pytest.raises(FlowError, match="being worked by run"):
            await Work(runner.github, runner.config, runner.agents).run(5, Developer())
        return runner.agents.make_plans(batch)

    runner.agents.plans.side_effect = plan
    runner.run()

    assert runner.lock.holder() is None


def test_live_lock_refused(runner: Runner) -> None:
    runner.lock.take("other")
    holder = runner.lock.holder()

    with pytest.raises(FlowError, match="being worked by run other"):
        runner.run()

    assert holder is not None
    assert runner.lock.holder() == holder
    runner.assert_no_writes()


def test_stale_lock_and_continued_units(runner: Runner, monkeypatch: pytest.MonkeyPatch) -> None:
    runner.lock.take("dead")
    holder = runner.lock.holder()
    monkeypatch.setattr(LockHolder, "alive", property(lambda self: False))
    runner.status[5] = runner.config.started_status
    runner.status[6] = runner.config.review_status
    runner.status[7] = runner.config.ready_status
    runner.saved_plans[7] = "Previous plan"
    earlier = runner.commit_unit(5)
    runner.commit_unit(6)

    with pytest.raises(FlowStopped, match="locked by a run that is gone"):
        runner.run(Developer(decline="Take the lock over?"))

    assert runner.lock.holder() == holder
    runner.assert_no_writes()

    developer = Developer()
    runner.run(developer)

    assert (
        f"#5 is {runner.config.started_status}, #6 is {runner.config.review_status}. Continue them?"
        in developer.questions
    )
    (planned,) = runner.agents.plans.await_args_list
    assert runner.agents.make_plans(planned.args[0]) == {7: "Plan for #7"}
    assert runner.saved_plans[7] == "Plan for #7"
    assert runner.prepare.await_args_list[0].kwargs["ahead"] is True
    assert runner.repo.descendant_of(runner.repo.head.target, pygit2.Oid(hex=earlier))
    assert runner.lock.holder() is None


@pytest.mark.parametrize("auto", [False, True], ids=["manual", "auto"])
def test_continue_declined_changes_nothing(runner: Runner, auto: bool) -> None:
    runner.status[5] = runner.config.started_status
    developer = Developer(decline="Continue them?")

    with pytest.raises(FlowStopped, match="#5 were not continued"):
        runner.run(developer, auto=auto)

    (question,) = [ask for ask in developer.asked if ask.text.endswith("Continue them?")]
    assert question.default == "no"
    assert runner.lock.holder() is None
    runner.assert_no_writes()


def test_none_eligible_names_blockers(runner: Runner) -> None:
    runner.units = runner.units[:2]
    runner.status[5] = runner.config.done_status
    runner.blockers[6] = [ticket(99, "Task")]
    developer = Developer()

    runner.run(developer)

    assert "Done: #5" in developer.messages
    assert "#6 is left, blocked by #99 Ticket 99" in developer.messages
    assert runner.lock.holder() is None
    runner.assert_no_writes()


def test_six_units_two_batches(runner: Runner) -> None:
    runner.units = [ticket(n, "Task") for n in UNITS]
    developer = Developer()

    result = runner.run(developer)

    assert [len(entry.args[0].units) for entry in runner.agents.plans.await_args_list] == [4, 2]
    assert all(runner.status[number] == runner.config.done_status for number in UNITS)
    assert (
        runner.github.project.set.await_args_list.count(
            call(M, runner.config.status_field, runner.config.started_status)
        )
        == 1
    )
    assert runner.prepare.await_count == 1
    assert runner.prepare.await_args_list[0].kwargs["ahead"] is False
    assert runner.push.await_count == 2
    runner.github.issue.close.assert_not_awaited()
    runner.pr.merge_at.assert_not_awaited()
    assert result.pull is not None and result.pull.state == "open"
    assert "Done: #5, #6, #7, #8, #9, #10" in developer.messages


@pytest.mark.parametrize(
    "kind,parent_kind",
    [
        ("Task", None),
        ("Task", "Epic"),
        ("Task", "Question"),
        ("Epic", None),
    ],
)
def test_non_unit_ticket_refused(runner: Runner, kind: str, parent_kind: str | None) -> None:
    runner.units[0] = ticket(5, kind)
    runner.github.issue.parent.side_effect = None
    runner.github.issue.parent.return_value = ticket(99, parent_kind) if parent_kind else None

    with pytest.raises(FlowError, match="runs a Feature, Bug or Maintenance that has units"):
        runner.run(number=5)

    runner.assert_no_lock_taken()
    runner.assert_no_writes()


@pytest.mark.parametrize("status", ["todo", "analysis", "review", "done", "closed"])
def test_m_status_refused(runner: Runner, status: str) -> None:
    if status == "closed":
        runner.parent = runner.parent.model_copy(update={"state": "closed"})
        message = "is closed"
    else:
        runner.status[M] = getattr(runner.config, f"{status}_status")
        message = "only an M that is"
    with pytest.raises(FlowError, match=message):
        runner.run()

    runner.assert_no_lock_taken()
    runner.assert_no_writes()


def test_no_project_refused(runner: Runner) -> None:
    runner.github.config.project = None

    with pytest.raises(FlowError, match="No project is set"):
        runner.run()

    runner.assert_no_lock_taken()
    runner.assert_no_writes()


def test_closed_units_nothing_to_run(runner: Runner) -> None:
    runner.units = [unit.model_copy(update={"state": "closed"}) for unit in runner.units]
    developer = Developer()

    runner.run(developer)

    assert f"Nothing to run: every unit of #{M} is done" in developer.messages
    assert runner.lock.holder() is None
    runner.assert_no_writes()


def test_fix_declined_keeps_commits(runner: Runner) -> None:
    runner.agents.review_result = Review(blocking=("Finding",), by_unit={5: ("Finding",)})

    with pytest.raises(FlowStopped, match="Stopped before fixing"):
        runner.run(Developer(decline="Continue with fixing?"))

    assert all(runner.status[unit.number] == runner.config.started_status for unit in runner.units)
    assert len(asyncio.run(Commits(runner.worktree.path).since(runner.base))) == len(runner.units)
    assert runner.lock.holder() is None


def test_failed_checks_fixed_then_done(runner: Runner) -> None:
    failed = Check(name="CI", status="completed", conclusion="failure")
    runner.pr.checks.side_effect = [[failed], [failed.model_copy(update={"conclusion": "success"})]]

    runner.run()

    assert (
        runner.push.await_count == len(runner.agents.reviews) == runner.pr.checks.await_count == 2
    )
    assert runner.agents.reviews[0][1] != runner.agents.reviews[1][1]
    assert all(runner.status[unit.number] == runner.config.done_status for unit in runner.units)


def test_second_batch_base_head(runner: Runner) -> None:
    runner.config = runner.config.model_copy(update={"batch_size": 2})

    runner.run()

    first, second = runner.agents.reviews
    assert first[0] == runner.base
    assert second[0] == first[1]


@pytest.mark.parametrize("failure", ["plan", "status", "parent", "push", "done"])
def test_failed_write_releases_lock(runner: Runner, failure: str) -> None:
    def save_plan(number: int, name: str, body: str, *, type: str) -> None:
        if number == 6:
            raise GitHubError("Cannot save")
        runner.save_plan(number, name, body, type=type)

    def set_status(number: int, field: str, value: str) -> FieldChange:
        if (number, value) == {
            "status": (6, runner.config.ready_status),
            "parent": (M, runner.config.started_status),
            "done": (7, runner.config.done_status),
        }[failure]:
            raise GitHubError("Cannot move")
        return runner.set_status(number, field, value)

    if failure == "plan":
        runner.github.artifact.put.side_effect = save_plan
    elif failure == "push":
        runner.push.side_effect = GitHubError("Cannot push")
    else:
        runner.github.project.set.side_effect = set_status
    if failure == "done":
        # A continued unit can have an earlier commit than a unit marked Done before it.
        runner.status[7] = runner.config.started_status
        runner.commit_unit(7)

    order = r"#7, #5, #6" if failure == "done" else r"#5, #6, #7"
    with pytest.raises(FlowError, match=rf"{order}.*Cannot"):
        runner.run()

    assert runner.lock.holder() is None
    head = runner.repo.head.target
    runner.github.artifact.put.side_effect = runner.save_plan
    runner.github.project.set.side_effect = runner.set_status
    runner.push.side_effect = runner.push_branch
    developer = Developer()
    runner.run(developer)

    assert runner.lock.holder() is None
    assert runner.repo.head.target == head or runner.repo.descendant_of(
        runner.repo.head.target, head
    )
    assert all(runner.status[unit.number] == runner.config.done_status for unit in runner.units)
    if failure in ("plan", "status", "parent"):
        assert runner.agents.plans.await_count == 2
    else:
        assert runner.agents.plans.await_count == 1
        assert any(question.endswith("Continue them?") for question in developer.questions)


def test_unpushed_stray_commit_refused(runner: Runner) -> None:
    runner.units = runner.units[:1]
    runner.status[5] = runner.config.ready_status
    repo = runner.repo
    (runner.worktree.path / "stray.txt").write_text("stray\n", encoding="utf-8")
    repo.index.add("stray.txt")
    repo.index.write()
    author = pygit2.Signature("Developer", "developer@example.com")
    stray = repo.create_commit(
        "HEAD", author, author, "Add a stray file", repo.index.write_tree(), [repo.head.target]
    )

    with pytest.raises(FlowError, match=rf"not pushed.*{str(stray)[:7]} `Add a stray file`"):
        runner.run()

    runner.agents.plans.assert_not_awaited()
    runner.push.assert_not_awaited()
    runner.github.project.set.assert_not_awaited()
    assert runner.lock.holder() is None


def test_unpushed_commits_beyond_cap_continued_first(runner: Runner) -> None:
    runner.units = [ticket(n, "Task") for n in UNITS[:5]]
    for number in UNITS[1:5]:
        runner.status[number] = runner.config.started_status
        runner.commit_unit(number)
    kept = runner.repo.head.target
    developer = Developer()

    runner.run(developer)

    assert (
        ", ".join(f"#{n} is {runner.config.started_status}" for n in UNITS[1:5])
        + ". Continue them?"
        in developer.questions
    )
    (planned,) = runner.agents.plans.await_args_list
    assert [unit.ticket.number for unit in planned.args[0].units] == [5]
    first, second = runner.agents.reviews
    assert first[0] == runner.base
    assert second[0] == first[1]
    assert runner.repo.descendant_of(runner.repo.head.target, kept)
    assert all(runner.status[number] == runner.config.done_status for number in UNITS[:5])
