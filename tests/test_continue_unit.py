import asyncio
import os
from collections.abc import Callable
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pygit2
import pytest
import typer
from rich.console import Console

from fugue.cli.reporter import RichReporter
from fugue.core.agents import AgentRunner, Job, Prompts, Role
from fugue.core.github import Github
from fugue.core.gitops import Commits, Repository
from fugue.core.reporting import (
    DECISION,
    Answer,
    Ask,
    Chat,
    Event,
    Message,
    Question,
    Reporter,
    SilentReporter,
)
from fugue.core.work import Work
from fugue.core.work.config import WorkConfig
from fugue.core.work.result import WorkResult
from fugue.core.work.unit.decision import Decision
from fugue.core.work.unit.decision_table import DecisionTable
from fugue.core.work.unit.sdk_agents import SdkUnitAgents
from fugue.errors import FlowError, FlowStopped, RepositoryError
from fugue.models import (
    Artifact,
    Check,
    FieldChange,
    ProjectItem,
    PullRequest,
    ReviewThread,
    ThreadComment,
    Ticket,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)
UNIT = 5
FINDING = "**Blocking** the table is never closed"
PUSH_QUESTION = "Continue with “Push and open the pull request”?"
BODY = "## Summary\n\nx\n\n## Details\n\n_Pending._\n"
DECISION_BLOCK = (
    "Stopped.\n\n## Needs a decision\n\n**Question:** Which storage?\n\n**Choices:**\n"
    "1. Memory\n2. Disk\n\n**Recommended:** 2 - It survives a restart.\n\n"
    "**Constraint:** none\n"
)


def ticket(number: int, issue_type: str) -> Ticket:
    return Ticket(
        number=number,
        title=f"Ticket {number}",
        issue_type=issue_type,
        state="open",
        updated_at=NOW,
        url=f"https://github.com/Folt-CLI/fugue/issues/{number}",
    )


def commit_file(path: Path, name: str, unit: int = UNIT, tag: str = "Task") -> str:
    """Commit a new file in the checkout at `path`, as a unit's agent would."""
    repo = pygit2.Repository(str(path))
    (path / name).write_text(f"{name}\n", encoding="utf-8")
    repo.index.read()
    repo.index.add(name)
    repo.index.write()
    author = pygit2.Signature("Developer", "developer@example.com")
    message = f"{tag}[#{unit}]: add {name}\n\nSummary: add a file."
    tree = repo.index.write_tree()
    return str(repo.create_commit("HEAD", author, author, message, tree, [repo.head.target]))


def push(path: Path, branch: str) -> None:
    repo = pygit2.Repository(str(path))
    repo.remotes["origin"].push([f"refs/heads/{branch}:refs/heads/{branch}"])


class Developer(SilentReporter):
    """Answers the questions of a run: whether to continue it, and whether to fix."""

    def __init__(
        self,
        *,
        resume: str = "yes",
        fix: str = "no",
        push: str = "yes",
        decision: str | list[str] | None = None,
        converse: bool = True,
    ) -> None:
        """`decision` is the answer to a decision question, or the answers to several in turn:
        None picks the recommendation, and "Stop" stops the run."""
        self.decisions = [decision] if isinstance(decision, str) else list(decision or [])
        self.converse = converse
        self.resume = resume
        self.fix = fix
        self.push = push
        self.asked: list[Ask | Chat] = []
        self.messages: list[Message] = []

    @property
    def can_converse(self) -> bool:
        return self.converse

    async def report(self, event: Event) -> None:
        if isinstance(event, Message):
            self.messages.append(event)

    async def ask(self, question: Question) -> Answer:
        assert isinstance(question, Ask | Chat)
        self.asked.append(question)
        if isinstance(question, Chat):
            return Answer(values=("Use disk",), other=True)
        if DECISION in question.tags:
            return Answer(values=(self.decisions.pop(0) if self.decisions else question.default,))
        if question.text.endswith("Continue it?"):
            return Answer(values=(self.resume,))
        if question.text.endswith("Continue with fixing?"):
            return Answer(values=(self.fix,))
        if question.text == PUSH_QUESTION:
            return Answer(values=(self.push,))
        return Answer(values=("yes",))


class Project:
    """A repository with an origin, and the GitHub around one unit of Size S."""

    def __init__(self, tmp_path: Path) -> None:
        origin = tmp_path / "origin.git"
        pygit2.init_repository(str(origin), bare=True, initial_head="develop")
        self.root = tmp_path / "clone"
        repo = pygit2.init_repository(str(self.root), initial_head="develop")
        repo.config["user.name"] = "Developer"
        repo.config["user.email"] = "developer@example.com"
        author = pygit2.Signature("Developer", "developer@example.com")
        tree = repo.index.write_tree()
        repo.create_commit("HEAD", author, author, "Initial[#1]: start", tree, [])
        repo.remotes.create("origin", str(origin))
        push(self.root, "develop")
        self.origin = pygit2.Repository(str(origin))

        self.config = WorkConfig(base_branch="develop", record_runs=False, ci_grace=0)
        self.status = self.config.todo_status
        self.parent: Ticket | None = None
        self.plan: str | None = None
        self.threads: list[ReviewThread] = []
        self.pull: PullRequest | None = None
        self.jobs: list[Job] = []
        self.steps: list[Callable[[Path], object]] = []
        self.verdicts: list[bool] = []
        self.review_answer = "## Non-blocking\n"
        self.implementation_answers: list[str] = []
        self.review_answers: list[str] = []
        self.body = BODY

        github = MagicMock(spec=Github)
        github.slug = "Folt-CLI/fugue"
        github.repository = Repository(root=self.root, owner="Folt-CLI", name="fugue")
        github.config = MagicMock(project=1)
        github.config.token.get_secret_value.return_value = "token"
        github.issue = SimpleNamespace(
            get=AsyncMock(
                side_effect=lambda number: ticket(UNIT, "Task").model_copy(
                    update={"body": self.body}
                )
            ),
            edit=AsyncMock(side_effect=self._edit),
            blocked_by=AsyncMock(return_value=[]),
            parent=AsyncMock(side_effect=lambda number: self.parent),
        )
        github.project = SimpleNamespace(
            details=AsyncMock(side_effect=self._item),
            item=AsyncMock(side_effect=self._item),
            set=AsyncMock(side_effect=self._set),
        )
        github.artifact = SimpleNamespace(
            find=AsyncMock(side_effect=self._find), put=AsyncMock(side_effect=self._put)
        )
        github.pr = SimpleNamespace(
            for_branch=AsyncMock(side_effect=lambda branch: self.pull),
            create=AsyncMock(side_effect=self._create),
            edit=AsyncMock(side_effect=lambda number, body: self.pull),
            link_issue=AsyncMock(return_value=True),
            checks=AsyncMock(return_value=[]),
            merge=AsyncMock(),
            merge_at=AsyncMock(),
        )
        github.review = SimpleNamespace(threads=AsyncMock(side_effect=lambda number: self.threads))
        self.github = github

    def run(self, developer: Reporter, **config: Any) -> WorkResult:
        runner = MagicMock(spec=AgentRunner, run=AsyncMock(side_effect=self._agent))
        flow = Work(
            self.github,
            self.config.model_copy(update=config),
            SdkUnitAgents(runner, Prompts(), self.github),
        )
        return asyncio.run(flow.run(UNIT, developer))

    def inputs(self, role: Role) -> list[str]:
        return [job.input for job in self.jobs if job.role is role]

    @property
    def branch(self) -> str:
        owner = self.parent.number if self.parent else UNIT
        kind = "feature" if self.parent else "task"
        return f"{kind}/{owner}-ticket-{owner}"

    @property
    def worktree(self) -> Path:
        return self.root / ".worktrees" / self.branch

    def local_head(self) -> str:
        return str(pygit2.Repository(str(self.worktree)).head.target)

    def remote_head(self) -> str:
        return str(self.origin.lookup_reference(f"refs/heads/{self.branch}").target)

    # ----- the fakes -----

    def _item(self, number: int) -> ProjectItem:
        return ProjectItem(
            id=1, kind="issue", title="Ticket", fields={"Status": self.status, "Size": "S"}
        )

    def _edit(self, number: int, *, body: str) -> Ticket:
        self.body = body
        return ticket(UNIT, "Task").model_copy(update={"body": body})

    def _set(self, number: int, field: str, to: str) -> FieldChange:
        if number == UNIT:
            self.status = to
        return FieldChange(issue=number, field=field, value=to)

    def _find(self, number: int, name: str) -> Artifact | None:
        if self.plan is None:
            return None
        return Artifact(
            number=1, id=1, type="plan", name=name, body=self.plan, url="https://example.com"
        )

    def _put(self, number: int, name: str, body: str, **_: object) -> Artifact:
        self.plan = body
        found = self._find(number, name)
        assert found is not None
        return found

    def _create(self, title: str, body: str, *, head: str, base: str) -> PullRequest:
        self.pull = PullRequest(
            number=9,
            title=title,
            body=body,
            state="open",
            head=head,
            base=base,
            sha="",
            updated_at=NOW,
            url="https://github.com/Folt-CLI/fugue/pull/9",
        )
        return self.pull

    async def _agent(self, job: Job, reporter: object) -> str:
        self.jobs.append(job)
        if job.role is Role.PLAN:
            return "# Plan\n\nAdd the files."
        if job.role is Role.IMPLEMENTATION:
            if self.steps:
                self.steps.pop(0)(job.cwd)
            return self.implementation_answers.pop(0) if self.implementation_answers else "done"
        blocked = self.verdicts.pop(0) if self.verdicts else False
        thread = ReviewThread(
            id="thread-1",
            resolved=not blocked,
            path="first.txt",
            line=1,
            comments=(ThreadComment(id=1, author="reviewer", body=FINDING),),
        )
        self.threads = [thread]
        return self.review_answers.pop(0) if self.review_answers else self.review_answer


def add(name: str, **kwargs: Any) -> Callable[[Path], str]:
    return lambda path: commit_file(path, name, **kwargs)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    # Settings of this repository or of the developer must not reach the run.
    for name in [name for name in os.environ if name.startswith("FUGUE_")]:
        monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return Project(tmp_path)


def stop_at_review(project: Project) -> None:
    """A first run that commits, pushes and stops at the fix question after the review."""
    project.steps = [add("first.txt")]
    project.verdicts = [True]
    with pytest.raises(FlowStopped):
        project.run(Developer())
    project.jobs.clear()


def test_work_never_merges(project: Project) -> None:
    project.steps = [add("first.txt")]

    result = project.run(Developer())

    assert result.status == project.config.done_status
    assert project.pull is not None and project.pull.state == "open"
    project.github.pr.merge.assert_not_awaited()
    project.github.pr.merge_at.assert_not_awaited()


def test_stopped_at_fix(project: Project) -> None:
    stop_at_review(project)
    assert project.status == project.config.review_status
    project.steps = [add("second.txt")]

    project.run(Developer())

    assert project.inputs(Role.PLAN) == []
    (implementation,) = project.inputs(Role.IMPLEMENTATION)
    assert "Add the files." in implementation
    assert f"# Fix this\n\n[conversation thread-1] first.txt:1\n  reviewer: {FINDING}" in (
        implementation
    )
    (review,) = project.inputs(Role.REVIEWER)
    assert "+first.txt" in review
    assert "+second.txt" in review
    assert project.status == project.config.done_status
    assert project.remote_head() == project.local_head()


def test_review_names_unit(project: Project) -> None:
    project.steps = [add("first.txt")]

    project.run(Developer())

    (review,) = [job for job in project.jobs if job.role is Role.REVIEWER]
    assert "Units under review: #5. Name one of them on every finding." in review.input
    (server,) = review.servers
    assert server.args[-2:] == ("--unit", "5")


def test_non_blocking_reported(project: Project) -> None:
    project.steps = [add("first.txt")]
    project.review_answer = "## Non-blocking\n\n- **Nit** `a.py:1`: typo."
    developer = Developer()

    project.run(developer)

    assert any(
        message.level == "warning"
        and message.text
        == "1 non-blocking findings to file later (filing them is not built yet):\n"
        "- **Nit** (#5) `a.py:1`: typo."
        for message in developer.messages
    )


def test_non_blocking_rendered_literally(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    project.steps = [add("first.txt")]
    finding = "- **Nit** (#5) `app.py:1`: Replace the stray `[/bold]` tag."
    project.review_answer = f"## Non-blocking\n\n{finding}"
    monkeypatch.setattr(typer, "prompt", lambda *args, **kwargs: "yes")
    output = StringIO()
    reporter = RichReporter(Console(file=output, width=120))

    result = project.run(reporter, headless=True)

    assert result.status == project.config.done_status
    assert (
        f"1 non-blocking findings to file later (filing them is not built yet):\n{finding}\n"
        in output.getvalue()
    )


def test_review_solution(project: Project) -> None:
    solution = "Selected approach.\n\n### Constraints\n\n1. Keep the output stable."
    project.parent = ticket(4, "Feature").model_copy(
        update={"body": f"## Analysis\n\nEarlier options.\n\n## Solution\n\n{solution}"}
    )
    project.steps = [add("first.txt", tag="Feature")]

    project.run(Developer())

    (review,) = project.inputs(Role.REVIEWER)
    assert f"# The Solution of the M ticket #4\n\n{solution}\n\n# The plan" in review
    assert "Earlier options." not in review


@pytest.mark.parametrize(
    "body",
    [None, "## Analysis\n\nEarlier options.", "## Solution\n\n"],
    ids=["no-parent", "missing-solution", "empty-solution"],
)
def test_review_no_solution(project: Project, body: str | None) -> None:
    if body is not None:
        project.parent = ticket(4, "Feature").model_copy(update={"body": body})
    project.steps = [add("first.txt", tag="Feature" if project.parent else "Task")]

    project.run(Developer())

    (review,) = project.inputs(Role.REVIEWER)
    assert "# The Solution of the M ticket" not in review


def test_review_disputed(project: Project) -> None:
    project.steps = [add("first.txt")]
    project.verdicts = [True, False]

    project.run(Developer(fix="yes"))

    first, second = project.inputs(Role.REVIEWER)
    assert "This unit has been reviewed before." not in first
    assert "This unit has been reviewed before." in second
    _, fix = project.inputs(Role.IMPLEMENTATION)
    assert "does not qualify as blocking" in fix
    assert project.status == project.config.done_status


def test_review_continued(project: Project) -> None:
    stop_at_review(project)
    project.steps = [add("second.txt")]

    project.run(Developer())

    (review,) = project.inputs(Role.REVIEWER)
    assert "This unit has been reviewed before." in review


def test_answer_no(project: Project) -> None:
    project.status = project.config.started_status
    developer = Developer(resume="no")

    with pytest.raises(FlowStopped):
        project.run(developer)

    assert [question.text for question in developer.asked][-1] == (
        f"#{UNIT} is {project.config.started_status}. Continue it?"
    )
    assert not (project.root / ".git" / "fugue").exists()
    assert not (project.root / ".worktrees").exists()
    assert project.status == project.config.started_status
    project.github.project.set.assert_not_awaited()
    assert project.jobs == []


def test_commit_check_to_push(project: Project) -> None:
    project.steps = [add("first.txt")]
    developer = Developer()

    project.run(developer)

    questions = [question.text for question in developer.asked]
    commit_check = questions.index("Continue with “Check the commits”?")
    assert questions[commit_check + 1] == PUSH_QUESTION


def test_old_gate_settings(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = project.root / ".fugue"
    folder.mkdir()
    (folder / "config.toml").write_text(
        '[work]\nbase_branch = "develop"\nrecord_runs = false\nci_grace = 0\n'
        'gate_timeout = 0.01\n[work.gate]\nold = "false"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(project.root)
    monkeypatch.setenv("FUGUE_WORK_GATE", '{"old": "false"}')
    project.config = WorkConfig()
    project.steps = [add("first.txt")]

    project.run(Developer())

    assert project.status == project.config.done_status


def test_failed_checks(project: Project) -> None:
    project.steps = [add("first.txt"), add("fix.txt")]
    failed = Check(name="CI", status="completed", conclusion="failure")
    passed = failed.model_copy(update={"conclusion": "success"})
    project.github.pr.checks.side_effect = [[failed], [passed]]

    project.run(Developer(fix="yes"))

    first, fix = project.inputs(Role.IMPLEMENTATION)
    assert "# Fix this" not in first
    assert "# Fix this\n\n## CI: failure" in fix
    assert project.status == project.config.done_status


def test_cancelled_check_keeps_single_unit_behavior(project: Project) -> None:
    project.steps = [add("first.txt")]
    project.github.pr.checks.return_value = [
        Check(name="CI", status="completed", conclusion="cancelled")
    ]
    developer = Developer()

    project.run(developer)

    assert not any(ask.text.endswith("Continue with fixing?") for ask in developer.asked)
    assert project.status == project.config.done_status


def stop_before_push(project: Project) -> None:
    """A first run that commits and stops before any push."""
    project.steps = [add("first.txt")]
    with pytest.raises(FlowStopped):
        project.run(Developer(push="no"))
    project.jobs.clear()


def test_never_pushed(project: Project) -> None:
    stop_before_push(project)
    earlier = project.local_head()
    assert project.pull is None
    project.steps = [add("fixed.txt")]

    project.run(Developer())

    (implementation,) = project.inputs(Role.IMPLEMENTATION)
    assert "Add the files." in implementation
    assert "# Fix this" not in implementation
    assert project.status == project.config.done_status
    assert project.remote_head() == project.local_head()
    assert project.origin.descendant_of(
        pygit2.Oid(hex=project.remote_head()), pygit2.Oid(hex=earlier)
    )


def test_no_new_commit(project: Project) -> None:
    stop_at_review(project)
    project.threads = []
    head = project.local_head()

    project.run(Developer())

    (review,) = project.inputs(Role.REVIEWER)
    assert "This unit has been reviewed before." not in review
    assert project.local_head() == head
    assert project.status == project.config.done_status


def test_changed_nothing(project: Project) -> None:
    project.status = project.config.started_status
    project.plan = "# Plan"

    with pytest.raises(FlowError, match="changed nothing"):
        project.run(Developer())


def test_other_unit(project: Project) -> None:
    project.parent = ticket(4, "Feature")
    project.steps = [add("first.txt", tag="Feature")]
    project.verdicts = [True]
    with pytest.raises(FlowStopped):
        project.run(Developer())
    project.jobs.clear()
    other = commit_file(project.worktree, "other.txt", unit=6, tag="Feature")
    push(project.worktree, project.branch)
    project.github.pr.checks.reset_mock()
    foreign = project.threads[0].model_copy(update={"id": "thread-2", "path": "other.txt"})
    project.threads.append(foreign)

    project.run(Developer())

    implementation = project.inputs(Role.IMPLEMENTATION)[0]
    assert "thread-1" in implementation
    assert "thread-2" not in implementation
    (review,) = project.inputs(Role.REVIEWER)
    assert "+first.txt" in review
    assert "other.txt" not in review
    project.github.pr.checks.assert_awaited_once_with(9, sha=other)
    assert project.status == project.config.done_status


def test_findings_by_named_unit(project: Project) -> None:
    project.parent = ticket(4, "Feature")
    project.steps = [add("first.txt", tag="Feature")]
    project.verdicts = [True]
    with pytest.raises(FlowStopped):
        project.run(Developer())
    project.jobs.clear()
    commit_file(project.worktree, "other.txt", unit=6, tag="Feature")
    push(project.worktree, project.branch)
    project.threads = [
        ReviewThread(
            id="other-unit",
            resolved=False,
            path="first.txt",
            line=1,
            comments=(ThreadComment(id=1, author="reviewer", body="**Blocking** (#6): a"),),
        ),
        ReviewThread(
            id="this-unit",
            resolved=False,
            path="other.txt",
            line=1,
            comments=(ThreadComment(id=2, author="reviewer", body="**Blocking** (#5): b"),),
        ),
    ]

    project.run(Developer())

    (implementation,) = project.inputs(Role.IMPLEMENTATION)
    assert "reviewer: **Blocking** (#5): b" in implementation
    assert "reviewer: **Blocking** (#6): a" not in implementation


def test_files_follow_renames(project: Project) -> None:
    repo = pygit2.Repository(str(project.root))
    base = str(repo.head.target)
    commit_file(project.root, "parser.txt")
    repo.index.read()
    (project.root / "parser.txt").rename(project.root / "reader.txt")
    repo.index.remove("parser.txt")
    repo.index.add("reader.txt")
    repo.index.write()
    author = pygit2.Signature("Developer", "developer@example.com")
    tree = repo.index.write_tree()
    other = repo.create_commit("HEAD", author, author, "x", tree, [repo.head.target])
    commit_file(project.root, "elsewhere.txt", unit=6)

    theirs = {str(other), str(repo.head.target)}
    files = asyncio.run(Commits(project.root).files_since(base, frozenset(theirs)))

    assert files == {"parser.txt", "reader.txt"}


@pytest.mark.parametrize("worktree_kept", [True, False], ids=["worktree", "no-worktree"])
def test_branch_ahead(worktree_kept: bool, project: Project) -> None:
    stop_at_review(project)
    local = commit_file(project.worktree, "unpushed.txt")
    if not worktree_kept:
        repo = pygit2.Repository(str(project.root))
        name = project.branch.replace("/", "-")
        project.worktree.rename(project.root.parent / "removed")
        repo.lookup_worktree(name).prune(True)

    project.run(Developer())

    assert project.local_head() == local
    assert project.remote_head() == local


@pytest.mark.parametrize("problem", ["diverged", "uncommitted"])
def test_refused_worktree(problem: str, project: Project) -> None:
    stop_at_review(project)
    if problem == "uncommitted":
        (project.worktree / "leftover.txt").write_text("leftover", encoding="utf-8")
        message = "uncommitted changes"
    else:
        remote = project.remote_head()
        commit_file(project.worktree, "theirs.txt")
        push(project.worktree, project.branch)
        repo = pygit2.Repository(str(project.worktree))
        repo.reset(pygit2.Oid(hex=remote), pygit2.enums.ResetMode.HARD)
        commit_file(project.worktree, "ours.txt")
        message = "diverged"
    head = project.local_head()

    with pytest.raises(RepositoryError, match=message):
        project.run(Developer())

    assert project.local_head() == head
    assert project.jobs == []


def test_todo_ahead(project: Project) -> None:
    stop_at_review(project)
    commit_file(project.worktree, "unpushed.txt")
    project.status = project.config.todo_status

    with pytest.raises(RepositoryError, match="commits that origin"):
        project.run(Developer())


def test_not_permission(project: Project) -> None:
    project.status = project.config.review_status
    developer = Developer(resume="no")

    with pytest.raises(FlowStopped):
        project.run(developer, auto=True)

    (question,) = developer.asked
    assert question.text.endswith("Continue it?")
    assert isinstance(question, Ask)
    assert question.options == ("yes", "no")
    assert question.default == "no"
    assert question.tags == ()


def test_continued_twice(project: Project) -> None:
    stop_at_review(project)
    project.steps = [add("second.txt")]
    project.verdicts = [True]
    with pytest.raises(FlowStopped):
        project.run(Developer())
    project.jobs.clear()
    project.steps = [add("third.txt")]

    project.run(Developer())

    (review,) = project.inputs(Role.REVIEWER)
    for name in ("first.txt", "second.txt", "third.txt"):
        assert f"+{name}" in review


def test_missing_plan(project: Project) -> None:
    project.status = project.config.started_status

    with pytest.raises(FlowError, match=r"has no plan\.md"):
        project.run(Developer())


def test_other_status(project: Project) -> None:
    project.status = project.config.done_status
    developer = Developer()

    with pytest.raises(FlowError, match=r"can be started, .* can be continued"):
        project.run(developer)

    assert developer.asked == []


def test_implementation_decision_asks(project: Project) -> None:
    project.implementation_answers = [DECISION_BLOCK]
    project.steps = [add("first.txt"), add("second.txt")]
    developer = Developer()

    result = project.run(developer)

    first, second = project.inputs(Role.IMPLEMENTATION)
    assert "# Fix this" not in first
    assert "Decision: Which storage?\nAnswer: Disk" in second
    assert "# Fix this" in second
    assert result.status == project.config.done_status
    assert project.remote_head() == project.local_head()


def test_implementation_decision_not_pushed(project: Project) -> None:
    project.implementation_answers = [DECISION_BLOCK]
    project.steps = [add("first.txt")]

    with pytest.raises(FlowStopped):
        project.run(Developer(decision="Stop"))

    assert project.pull is None
    with pytest.raises(KeyError):
        project.remote_head()
    assert project.local_head() != str(project.origin.lookup_reference("refs/heads/develop").target)


def test_implementation_decision_keeps_commits(project: Project) -> None:
    project.implementation_answers = [DECISION_BLOCK]
    first = ""

    def commit_first(path: Path) -> None:
        nonlocal first
        first = commit_file(path, "first.txt")

    project.steps = [commit_first, add("second.txt")]

    project.run(Developer())

    repo = pygit2.Repository(str(project.worktree))
    assert repo.descendant_of(repo.head.target, pygit2.Oid(hex=first))
    (review,) = project.inputs(Role.REVIEWER)
    assert "+first.txt" in review


def test_implementation_no_decision(project: Project) -> None:
    project.steps = [add("first.txt")]
    developer = Developer()

    result = project.run(developer)

    assert result.status == project.config.done_status
    assert project.remote_head() == project.local_head()
    assert len(project.inputs(Role.REVIEWER)) == 1
    assert not [question for question in developer.asked if DECISION in question.tags]


def test_implementation_decision_keep_code(project: Project) -> None:
    project.implementation_answers = [DECISION_BLOCK]
    project.steps = [add("first.txt")]

    result = project.run(Developer(decision="Memory"))

    assert len(project.inputs(Role.IMPLEMENTATION)) == 2
    assert result.status == project.config.done_status
    assert project.remote_head() == project.local_head()


def test_implementation_prompt_decision() -> None:
    prompt = Prompts().agent(Role.IMPLEMENTATION)

    assert "## Needs a decision" in prompt
    assert "Decisions table" in prompt
    assert "re-sizing" not in prompt


REVIEW_DECISION = "## Blocking\n\n- `first.txt:1`: the table is never closed\n\n" + DECISION_BLOCK


def test_review_decision_with_findings(project: Project) -> None:
    project.steps = [add("first.txt"), add("second.txt")]
    project.verdicts = [True, False]
    project.review_answers = [REVIEW_DECISION]
    developer = Developer()

    project.run(developer)

    _, second = project.inputs(Role.IMPLEMENTATION)
    assert "Answer: Disk" in second
    assert FINDING in second
    assert not [q for q in developer.asked if q.text.endswith("Continue with fixing?")]


def test_review_decision_not_posted(project: Project) -> None:
    project.steps = [add("first.txt"), add("second.txt")]
    project.verdicts = [True, False]
    project.review_answers = [REVIEW_DECISION]

    project.run(Developer())

    project.github.pr.edit.assert_not_awaited()
    assert project.pull is not None and "Which storage?" not in project.pull.body
    for call in project.github.issue.edit.await_args_list:
        body = call.kwargs["body"]
        assert all(
            "Which storage?" not in line or line.startswith("|") for line in body.split("\n")
        )


def test_review_decision_only(project: Project) -> None:
    project.steps = [add("first.txt")]
    project.verdicts = [False]
    project.review_answers = [DECISION_BLOCK]

    with pytest.raises(FlowStopped):
        project.run(Developer(decision="Stop"))

    assert project.status == project.config.review_status
    done = [
        call
        for call in project.github.project.set.await_args_list
        if call.args[2:] == (project.config.done_status,)
    ]
    assert done == []


def test_review_no_decision(project: Project) -> None:
    project.steps = [add("first.txt")]
    developer = Developer()

    result = project.run(developer)

    assert result.status == project.config.done_status
    assert not [q for q in developer.asked if DECISION in q.tags]


def test_review_blocking_no_decision(project: Project) -> None:
    stop_at_review(project)

    assert project.status == project.config.review_status


def test_review_decision_malformed(project: Project) -> None:
    project.steps = [add("first.txt"), add("second.txt")]
    project.verdicts = [False, False]
    project.review_answers = [
        "## Needs a decision\n\n**Question:** Which storage?\n\n**Choices:**\n1. Memory\n"
    ]
    developer = Developer()

    project.run(developer)

    (chat,) = [q for q in developer.asked if isinstance(q, Chat)]
    assert chat.tags == (DECISION,)
    assert "Answer: Use disk" in project.inputs(Role.IMPLEMENTATION)[1]


def test_reviewer_prompt_decision() -> None:
    prompts = Prompts()
    prompt = prompts.agent(Role.REVIEWER)
    assert "## Needs a decision" in prompt
    assert "never call `approve`" in prompt or "Never call `approve`" in prompt
    assert prompts.review_response().missing("## Blocking\n\nNone.\n") == []
    assert prompts.review_response().missing(REVIEW_DECISION) == []


def leave_pending(project: Project, *questions: str) -> None:
    """A first run that commits and stops before any push, and decisions left `Pending` on the
    unit's ticket, as a run that stopped at them would leave them."""
    stop_before_push(project)
    table = DecisionTable(project.github)
    for question in questions:
        raised = Decision.make(question, ("Memory", "Disk"), "Disk", "It survives.", None, "block")
        asyncio.run(table.write_pending(UNIT, raised))


def decision_questions(developer: Developer) -> list[str]:
    return [question.text for question in developer.asked if DECISION in question.tags]


def test_continue_one_pending(project: Project) -> None:
    leave_pending(project, "Which storage?")
    project.steps = [add("second.txt")]
    developer = Developer()

    project.run(developer)

    texts = [question.text for question in developer.asked]
    assert texts[0].endswith("Continue it?")
    assert decision_questions(developer) == ["Which storage?"]
    assert not any(
        "Implement the change" in text for text in texts[: texts.index("Which storage?")]
    )
    (implementation,) = project.inputs(Role.IMPLEMENTATION)
    assert "# Fix this\n\nDecision: Which storage?\nAnswer: Disk" in implementation
    assert "| Answered (recommended) | Disk |" in project.body


def test_continue_two_pending(project: Project) -> None:
    leave_pending(project, "First?", "Second?")
    project.steps = [add("second.txt")]
    developer = Developer()

    project.run(developer)

    assert decision_questions(developer) == ["First?", "Second?"]
    (implementation,) = project.inputs(Role.IMPLEMENTATION)
    assert "Decision: First?" in implementation and "Decision: Second?" in implementation
    assert project.body.count("| Answered (recommended) |") == 2


def test_continue_stop_middle(project: Project) -> None:
    leave_pending(project, "First?", "Second?")
    project.steps = [add("second.txt")]

    with pytest.raises(FlowStopped):
        project.run(Developer(decision=["Disk", "Stop"]))

    assert project.inputs(Role.IMPLEMENTATION) == []
    assert project.body.count("| Answered (recommended) |") == 1
    assert project.body.count("| Pending |") == 1
    assert project.status == project.config.started_status


def test_continue_no_person(project: Project) -> None:
    leave_pending(project, "Which storage?")
    developer = Developer(converse=False)

    with pytest.raises(FlowStopped):
        project.run(developer)

    assert project.jobs == []
    assert decision_questions(developer) == []
    text = developer.messages[-1].text
    assert "Decision for the developer" in text and "fugue work 5" in text
    assert "| Pending |" in project.body


def test_continue_killed_while_asking(project: Project) -> None:
    leave_pending(project, "Which storage?")
    with pytest.raises(FlowStopped):
        project.run(Developer(decision="Stop"))
    project.steps = [add("second.txt")]
    developer = Developer()

    project.run(developer)

    assert decision_questions(developer) == ["Which storage?"]
    assert project.body.count("Which storage?") == 1


def test_continue_no_pending(project: Project) -> None:
    stop_before_push(project)
    project.steps = [add("second.txt")]
    developer = Developer()

    project.run(developer)

    assert decision_questions(developer) == []
    assert project.status == project.config.done_status
