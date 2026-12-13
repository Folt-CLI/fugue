import asyncio
import os
import shlex
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pygit2
import pytest
from githubkit.exception import RequestTimeout
from httpx2 import ReadTimeout, Request
from test_merge_base import AUTHOR, add_commit, setup_origin
from test_resolution import DECISION
from typer.testing import CliRunner

from fugue.cli.app import app
from fugue.cli.tui import WorkApp
from fugue.cli.tui.action import ActionWindow
from fugue.core.agents import AgentRunner, FakeAdapter, Job, Prompts
from fugue.core.github import Github
from fugue.core.gitops import BranchLock, Commits, Repository
from fugue.core.gitops.lock import LockHolder
from fugue.core.reporting import DECISION as DECISION_TAG
from fugue.core.reporting import Answer, Ask, Event, Message, Question, SilentReporter
from fugue.core.work import DeliveryFlow, WorkConfig, WorkResult
from fugue.core.work.delivery.answers import AnswerSource
from fugue.core.work.delivery.lookup import Lookup, SdkLookup
from fugue.core.work.delivery.record import DecisionSettlement, SettlementRecord
from fugue.core.work.delivery.resolver import Resolver, SdkResolver
from fugue.core.work.delivery.resolver_input import ResolverInput
from fugue.core.work.delivery.review import MergeReviewer, SdkMergeReviewer
from fugue.errors import AgentError, FlowError, FlowStopped, GitHubError, RepositoryError
from fugue.models import Check, ProjectField, ProjectItem, ProjectOption, PullRequest, Ticket

M = 273
FIRST = 308
SECOND = 309
LEFT_OUT = 310
PULL = 311
NEW_UNIT = 312
HEAD = "a" * 40
NOW = datetime(2026, 12, 1, tzinfo=UTC)
URL = "https://github.com/Folt-CLI/fugue"
APPROVAL = "Approve the merge?"
MERGE_CHECKPOINT = "Continue with “Merge the pull request”?"
CLOSE_CHECKPOINT = "Continue with “Close the delivered tickets”?"
ALREADY_DELIVERED = f"#{M} is already delivered"


class Developer(SilentReporter):
    def __init__(
        self,
        *,
        decline: str | None = None,
        decision_answer: str | None = None,
        on_approval: Callable[[], None] | None = None,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        self.asked: list[Ask] = []
        self.messages: list[str] = []
        self.decline = decline
        self.decision_answer = decision_answer
        self.on_approval = on_approval
        self.on_close = on_close

    async def report(self, event: Event) -> None:
        if isinstance(event, Message):
            self.messages.append(event.text)

    @property
    def can_converse(self) -> bool:
        return self.decision_answer is not None

    async def ask(self, question: Question) -> Answer:
        assert isinstance(question, Ask)
        self.asked.append(question)
        if DECISION_TAG in question.tags:
            assert self.decision_answer is not None
            return Answer(values=(self.decision_answer,))
        if question.text == APPROVAL and self.on_approval is not None:
            self.on_approval()
        if question.text == CLOSE_CHECKPOINT and self.on_close is not None:
            self.on_close()
        decline = self.decline is not None and question.text.endswith(self.decline)
        return Answer(values=("no" if decline else "yes",))

    @property
    def questions(self) -> list[str]:
        return [question.text for question in self.asked]


def ticket(number: int, issue_type: str) -> Ticket:
    return Ticket(
        number=number,
        title=f"Ticket {number}",
        issue_type=issue_type,
        state="open",
        updated_at=NOW,
        url=f"{URL}/issues/{number}",
    )


def project_field(id: int, name: str, *values: str) -> ProjectField:
    return ProjectField(
        id=id,
        name=name,
        type="single_select",
        options=tuple(
            ProjectOption(id=str(index), name=value) for index, value in enumerate(values)
        ),
    )


class Delivery:
    def __init__(self, root: Path) -> None:
        pygit2.init_repository(str(root), initial_head="develop")
        self.config = WorkConfig(base_branch="develop", record_runs=False, ci_grace=0)
        self.tickets = {number: ticket(number, "Task") for number in (FIRST, SECOND, LEFT_OUT)}
        self.tickets[M] = ticket(M, "Feature")
        self.tickets[LEFT_OUT] = self.tickets[LEFT_OUT].model_copy(
            update={"state": "closed", "state_reason": "not_planned"}
        )
        self.status = {number: self.config.done_status for number in self.tickets}
        self.dispositions: dict[int, str] = {}
        self.writes: list[tuple[int] | tuple[int, str, str]] = []
        self.parent: Ticket | None = None
        self.pull = PullRequest(
            number=PULL,
            title="Deliver the M",
            state="open",
            head=f"feature/{M}-ticket-{M}",
            base="develop",
            sha=HEAD,
            mergeable=True,
            updated_at=NOW,
            url=f"{URL}/pull/{PULL}",
        )
        github = MagicMock(spec=Github)
        github.repository = Repository(root=root, owner="Folt-CLI", name="fugue")
        github.slug = github.repository.slug
        github.config = SimpleNamespace(project=2)
        github.issue = SimpleNamespace(
            get=AsyncMock(side_effect=self.tickets.__getitem__),
            parent=AsyncMock(side_effect=lambda number: self.parent),
            sub_issues=AsyncMock(
                side_effect=lambda number, *, limit: [
                    self.tickets[n] for n in (FIRST, SECOND, LEFT_OUT)
                ]
            ),
            close=AsyncMock(side_effect=self.close),
        )
        github.pr = SimpleNamespace(
            for_delivery=AsyncMock(side_effect=lambda prefix: self.pull),
            get=AsyncMock(side_effect=lambda number: self.pull),
            checks=AsyncMock(return_value=[]),
            comment=AsyncMock(),
            commit_message=AsyncMock(return_value=None),
            merge_at=AsyncMock(side_effect=self.merge),
            merged_head=AsyncMock(return_value=HEAD),
        )
        github.review = SimpleNamespace(threads=AsyncMock(return_value=[]))
        github.field = SimpleNamespace(find=AsyncMock(return_value=None))
        github.project = SimpleNamespace(
            fields=AsyncMock(
                return_value=[
                    project_field(1, "Disposition", "Developed", "Merged"),
                    project_field(2, "Status", self.config.done_status),
                ]
            ),
            item=AsyncMock(side_effect=self.item),
            set=AsyncMock(side_effect=self.set_field),
        )
        self.github = github

    def item(self, number: int, *, columns: tuple[str, ...]) -> ProjectItem:
        fields = {"Status": self.status[number], "Disposition": self.dispositions.get(number, "")}
        return ProjectItem(
            id=number,
            kind="issue",
            number=number,
            title=self.tickets[number].title,
            fields={column: fields[column] for column in columns},
        )

    def set_field(self, number: int, field: str, value: str) -> None:
        assert self.pull.state == "merged"
        self.writes.append((number, field, value))
        if field == "Status":
            self.status[number] = value
        else:
            assert field == "Disposition"
            self.dispositions[number] = value

    def close(self, number: int) -> None:
        assert self.pull.state == "merged"
        self.writes.append((number,))
        self.tickets[number] = self.tickets[number].model_copy(update={"state": "closed"})

    def merge(self, number: int, sha: str) -> None:
        assert (number, sha) == (self.pull.number, self.pull.sha)
        self.pull = self.pull.model_copy(update={"state": "merged"})

    @property
    def lock(self) -> BranchLock:
        return BranchLock(self.github.repository, f"feature/{M}-ticket-{M}")

    def run(
        self,
        developer: Developer,
        *,
        number: int = M,
        auto: bool = False,
        resolver: Resolver | None = None,
        lookup: Lookup | None = None,
        reviewer: MergeReviewer | None = None,
    ) -> WorkResult:
        config = self.config.model_copy(update={"auto": auto})
        reviewer = reviewer or sdk_reviewer(FakeAdapter([CLEAN_REVIEW]))
        return asyncio.run(
            DeliveryFlow(self.github, config, resolver, lookup, reviewer).run(number, developer)
        )

    def assert_no_ticket_writes(self) -> None:
        self.github.project.set.assert_not_awaited()
        self.github.issue.close.assert_not_awaited()


@pytest.fixture
def delivery(tmp_path: Path) -> Delivery:
    return Delivery(tmp_path)


@pytest.fixture
def merge_cli(delivery: Delivery, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CliRunner:
    for name in [name for name in os.environ if name.startswith("FUGUE_")]:
        monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("GITHUB_TOKEN", "token")
    monkeypatch.setenv("FUGUE_WORK_BASE_BRANCH", "develop")
    monkeypatch.setenv("FUGUE_WORK_RECORD_RUNS", "false")
    monkeypatch.setenv("FUGUE_WORK_CI_GRACE", "0")
    monkeypatch.setattr("fugue.cli.commands.merge.Github", lambda config: delivery.github)
    return CliRunner()


def test_merge_command_delivers_m(merge_cli: CliRunner, delivery: Delivery) -> None:
    result = merge_cli.invoke(app, ["merge", str(M)], input="yes\n" * 20)

    assert result.exit_code == 0, result.output
    assert APPROVAL in result.output
    assert not (delivery.github.repository.root / ".worktrees").exists()
    assert f"Closed #{FIRST}, #{SECOND}, #{M}" in result.output
    delivery.github.pr.merge_at.assert_awaited_once_with(PULL, HEAD)


@pytest.fixture
def conflicting_delivery(delivery: Delivery, tmp_path: Path) -> Delivery:
    ours, _ = setup_origin(tmp_path / "origin", tmp_path, delivery.pull.head)
    delivery.pull = delivery.pull.model_copy(update={"sha": str(ours), "mergeable": False})
    delivery.github.config.token = SimpleNamespace(get_secret_value=lambda: "")
    repo = pygit2.Repository(str(tmp_path))
    repo.config["user.name"] = AUTHOR.name
    repo.config["user.email"] = AUTHOR.email
    return delivery


def sdk_resolver(adapter: FakeAdapter) -> SdkResolver:
    return SdkResolver(AgentRunner({"claude": adapter}), Prompts())


def test_delivery_commits_merge_before_approval(
    conflicting_delivery: Delivery, stop_at_push: None
) -> None:
    delivery = conflicting_delivery
    developer = Developer(decision_answer="Keep both")
    add_parent(delivery)
    delivery.tickets[M] = delivery.tickets[M].model_copy(update={"body": "**Builds on**\n\n- #7"})

    def read(number: int) -> Ticket:
        if number == 7:
            raise GitHubError("unreadable")
        return delivery.tickets[number]

    delivery.github.issue.get.side_effect = read
    followup = DECISION.replace(DECISION_QUESTION, "How many versions should remain?")
    responses = iter_responses(DECISION, followup, "## Resolved\n\n- a.txt: Kept both.")

    def resolve(job: Job, count: int, message: str) -> str:
        response = responses(job, count, message)
        if response.startswith("## Resolved"):
            (job.cwd / "check-report.json").write_text("{}")
        return response

    adapter = FakeAdapter(resolve)
    lookup = FakeAdapter(iter_responses(FOUND, "## Not found"))
    with pytest.raises(RepositoryError, match="stopped at push"):
        delivery.run(developer, resolver=sdk_resolver(adapter), lookup=sdk_lookup(lookup))

    assert "a.txt" in adapter.sessions[0].job.input
    assert APPROVAL not in developer.questions
    delivery.github.pr.merge_at.assert_not_awaited()
    repo = pygit2.Repository(str(adapter.sessions[0].job.cwd))
    commit = repo.head.peel(pygit2.Commit)
    assert "check-report.json" not in commit.tree
    assert (adapter.sessions[0].job.cwd / "check-report.json").read_text() == "{}"
    assert str(commit.parent_ids[0]) == delivery.pull.sha
    assert commit.message.startswith(f"Feature[#{M}]: Merge develop into {delivery.pull.head}\n")
    assert SettlementRecord.parse(commit.message) == SettlementRecord(
        files=(("a.txt", "Kept both."),),
        decisions=(
            DecisionSettlement(
                DECISION_QUESTION,
                AnswerSource.TICKET,
                "Keep the base behavior",
                1,
                "Keep the base behavior.",
            ),
            DecisionSettlement(
                "How many versions should remain?", AnswerSource.DEVELOPER, "Keep both"
            ),
        ),
        skipped=(7,),
    )
    assert [session.job.name for session in lookup.sessions] == ["lookup", "lookup 2"]
    assert delivery.github.issue.get.await_args_list == [call(M), call(7), call(1)]


def test_resolver_leaves_commit_to_fugue(
    conflicting_delivery: Delivery, stop_at_push: None
) -> None:
    delivery = conflicting_delivery

    def resolve(job: Job, count: int, message: str) -> str:
        repo = pygit2.Repository(str(job.cwd))
        assert str(repo.head.target) == delivery.pull.sha
        assert repo.state() == pygit2.enums.RepositoryState.MERGE
        (job.cwd / "a.txt").write_text("resolved\n")
        return "## Resolved"

    adapter = FakeAdapter(resolve)
    with pytest.raises(RepositoryError, match="stopped at push"):
        delivery.run(Developer(), resolver=sdk_resolver(adapter))

    cwd = adapter.sessions[0].job.cwd
    repo = pygit2.Repository(str(cwd))
    assert str(repo.head.target) != delivery.pull.sha
    assert repo.state() == pygit2.enums.RepositoryState.NONE
    assert (cwd / "a.txt").read_text() == "resolved\n"


def test_resolver_cannot_commit_unresolved_conflict_markers(conflicting_delivery: Delivery) -> None:
    delivery = conflicting_delivery
    adapter = FakeAdapter(["## Resolved\n\n- a.txt: Kept both."])

    with pytest.raises(RepositoryError, match=r"unresolved conflict markers in a\.txt"):
        delivery.run(Developer(), resolver=sdk_resolver(adapter))

    cwd = adapter.sessions[0].job.cwd
    repo = pygit2.Repository(str(cwd))
    assert repo.state() == pygit2.enums.RepositoryState.MERGE
    assert str(repo.head.target) == delivery.pull.sha
    assert repo.index.conflicts is not None
    delivery.github.pr.merge_at.assert_not_awaited()


def test_commit_failure_leaves_merge_in_progress(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = conflicting_delivery
    adapter = FakeAdapter(iter_responses("## Resolved"))
    monkeypatch.setattr(
        Commits, "commit_merge", AsyncMock(side_effect=RepositoryError("cannot commit"))
    )

    with pytest.raises(RepositoryError, match="cannot commit"):
        delivery.run(Developer(), resolver=sdk_resolver(adapter))

    repo = pygit2.Repository(str(adapter.sessions[0].job.cwd))
    assert repo.state() == pygit2.enums.RepositoryState.MERGE
    assert str(repo.head.target) == delivery.pull.sha
    delivery.github.pr.merge_at.assert_not_awaited()
    remote = pygit2.Repository(str(delivery.github.repository.root / "origin"))
    assert str(remote.references[f"refs/heads/{delivery.pull.head}"].target) == delivery.pull.sha


def test_resolver_commit_is_detected(conflicting_delivery: Delivery) -> None:
    def commit(job: Job, count: int, message: str) -> str:
        repo = pygit2.Repository(str(job.cwd))
        head = repo.head.peel(pygit2.Commit)
        add_commit(repo, "HEAD", [head.id, *repo.listall_mergeheads()], "Committed", {})
        return "## Resolved"

    adapter = FakeAdapter(commit)
    with pytest.raises(FlowError, match="resolver changed the worktree head"):
        conflicting_delivery.run(Developer(), resolver=sdk_resolver(adapter))


def test_resolver_without_outcome_stops_delivery(conflicting_delivery: Delivery) -> None:
    developer = Developer()
    resolver = sdk_resolver(FakeAdapter(["The files were edited."]))
    with pytest.raises(FlowError, match="The resolver must give one outcome"):
        conflicting_delivery.run(developer, resolver=resolver)

    assert APPROVAL not in developer.questions


def test_resolver_error_leaves_merge_in_progress(conflicting_delivery: Delivery) -> None:
    def fail(job: Job, count: int, message: str) -> str:
        raise AgentError("resolver unavailable")

    adapter = FakeAdapter(fail)
    with pytest.raises(AgentError, match="resolver unavailable"):
        conflicting_delivery.run(Developer(), resolver=sdk_resolver(adapter))

    repo = pygit2.Repository(str(adapter.sessions[0].job.cwd))
    assert repo.state() == pygit2.enums.RepositoryState.MERGE
    assert str(repo.head.target) == conflicting_delivery.pull.sha


def test_context_fetched_once(conflicting_delivery: Delivery, stop_at_push: None) -> None:
    delivery = conflicting_delivery
    delivery.tickets[FIRST] = delivery.tickets[FIRST].model_copy(
        update={"body": "## Summary\n\nUse the old behavior.\n\n## Details\n\nKeep private."}
    )
    adapter = FakeAdapter(
        iter_responses(f"## Needs context\n\n- #{FIRST}\n- #{FIRST}", "## Resolved")
    )
    developer = Developer()

    with pytest.raises(RepositoryError, match="stopped at push"):
        delivery.run(developer, resolver=sdk_resolver(adapter))

    first, second = [session.job for session in adapter.sessions]
    assert first.name == "resolver"
    assert second.name == "resolver 2"
    assert "# Tickets you asked for" not in first.input
    assert f"# Ticket #{FIRST}\n\nUse the old behavior." in second.input
    assert "Keep private." not in second.input
    assert delivery.github.issue.get.await_args_list == [call(M), call(FIRST)]
    assert APPROVAL not in developer.questions


def add_parent(delivery: Delivery) -> None:
    delivery.parent = ticket(1, "Question")
    delivery.tickets[1] = delivery.parent.model_copy(
        update={"body": "## Solution\n\nKeep the base behavior."}
    )


def sdk_lookup(adapter: FakeAdapter) -> SdkLookup:
    return SdkLookup(AgentRunner({"claude": adapter}), Prompts())


FOUND = "## Found in a parent\n\n**Ticket:** #1\n**Answer:** 2\n**Quote:** Keep the base behavior."
DECISION_QUESTION = "Which behavior should the merge preserve?"


@pytest.mark.parametrize("headless", [False, True])
def test_decision_settled_by_parent_is_not_asked(
    conflicting_delivery: Delivery,
    headless: bool,
    monkeypatch: pytest.MonkeyPatch,
    stop_at_push: None,
) -> None:
    delivery = conflicting_delivery
    add_parent(delivery)
    developer = Developer(decision_answer=None if headless else "Stop")
    lookup = FakeAdapter([FOUND])
    resolver = FakeAdapter(iter_responses(DECISION, "## Resolved"))
    gathered: list[ResolverInput] = []
    render = ResolverInput.render

    def capture(input: ResolverInput) -> str:
        gathered.append(input)
        return render(input)

    monkeypatch.setattr(ResolverInput, "render", capture)
    with pytest.raises(RepositoryError, match="stopped at push"):
        delivery.run(developer, resolver=sdk_resolver(resolver), lookup=sdk_lookup(lookup))

    assert not any(DECISION_TAG in question.tags for question in developer.asked)
    second = resolver.sessions[1].job.input
    assert "# Decisions already answered" in second
    assert "Keep the base behavior" in second
    assert "ticket #1" in second
    assert "Keep the base behavior." in second
    answer = gathered[1].answers[0]
    assert answer.recommended == "Keep the branch behavior"
    assert answer.choice == "Keep the base behavior"
    assert len(lookup.sessions) == 1


def iter_responses(*responses: str) -> Callable[[Job, int, str], str]:
    answers = iter(responses)

    def respond(job: Job, count: int, message: str) -> str:
        answer = next(answers)
        if answer.startswith("## Resolved"):
            (job.cwd / "a.txt").write_text("resolved\n")
        return answer

    return respond


@pytest.mark.parametrize("parents", ["available", "absent", "unreadable", "repeat"])
def test_unsettled_decision_goes_to_developer(
    conflicting_delivery: Delivery, parents: str, stop_at_push: None
) -> None:
    delivery = conflicting_delivery
    if parents != "absent":
        add_parent(delivery)
    if parents == "unreadable":

        def get(number: int) -> Ticket:
            if number == 1:
                raise GitHubError("unreadable")
            return delivery.tickets[number]

        delivery.github.issue.get.side_effect = get
    repeat = parents == "repeat"
    repeated = DECISION.replace("Which behavior", "WHICH   BEHAVIOR")
    decisions = (DECISION, repeated) if repeat else (DECISION,)
    resolver = FakeAdapter(iter_responses(*decisions, "## Resolved"))
    lookup = FakeAdapter([FOUND if repeat else "## Not found"])
    developer = Developer(decision_answer="Keep the branch behavior")

    with pytest.raises(RepositoryError, match="stopped at push"):
        delivery.run(developer, resolver=sdk_resolver(resolver), lookup=sdk_lookup(lookup))

    questions = [question for question in developer.asked if DECISION_TAG in question.tags]
    assert len(questions) == 1
    assert questions[0].text == (
        DECISION_QUESTION.replace("Which behavior", "WHICH   BEHAVIOR")
        if repeat
        else DECISION_QUESTION
    )
    assert questions[0].options == ("Keep the branch behavior", "Keep the base behavior", "Stop")
    assert questions[0].other == "Write an answer"
    assert len(lookup.sessions) == int(parents in ("available", "repeat"))
    final = resolver.sessions[-1].job.input
    assert "Keep the branch behavior" in final
    assert "the developer" in final
    if repeat:
        assert "Source: ticket #1" not in final
        assert "Answer: Keep the base behavior" not in final
        repo = pygit2.Repository(str(resolver.sessions[-1].job.cwd))
        record = SettlementRecord.parse(repo.head.peel(pygit2.Commit).message)
        assert record is not None
        assert record.decisions == (
            DecisionSettlement(
                DECISION_QUESTION,
                AnswerSource.TICKET,
                "Keep the base behavior",
                1,
                "Keep the base behavior.",
            ),
            DecisionSettlement(
                " ".join(questions[0].text.split()),
                AnswerSource.DEVELOPER,
                "Keep the branch behavior",
            ),
        )


@pytest.mark.parametrize("answer", [None, "Stop"])
def test_unanswered_decision_stops(conflicting_delivery: Delivery, answer: str | None) -> None:
    delivery = conflicting_delivery
    add_parent(delivery)
    resolver = FakeAdapter([DECISION])
    lookup = FakeAdapter(["## Not found"])
    developer = Developer(decision_answer=answer)

    with pytest.raises(FlowStopped, match="decision"):
        delivery.run(developer, resolver=sdk_resolver(resolver), lookup=sdk_lookup(lookup))

    assert len(resolver.sessions) == 1
    assert delivery.pull.state == "open"
    delivery.github.pr.merge_at.assert_not_awaited()
    delivery.github.pr.comment.assert_not_awaited()
    remote = pygit2.Repository(str(delivery.github.repository.root / "origin"))
    assert str(remote.references[f"refs/heads/{delivery.pull.head}"].target) == delivery.pull.sha
    if answer is None:
        assert any(f"fugue merge {M}" in message for message in developer.messages)


def test_headless_decision_stops_even_with_terminal_input(conflicting_delivery: Delivery) -> None:
    delivery = conflicting_delivery
    delivery.config = delivery.config.model_copy(update={"headless": True})
    add_parent(delivery)
    developer = Developer(decision_answer="Keep the branch behavior")
    resolver = FakeAdapter(iter_responses(DECISION, "## Resolved"))
    lookup = FakeAdapter(["## Not found"])

    with pytest.raises(FlowStopped, match="waits for the developer's decision"):
        delivery.run(
            developer, auto=True, resolver=sdk_resolver(resolver), lookup=sdk_lookup(lookup)
        )

    assert len(lookup.sessions) == 1
    assert len(resolver.sessions) == 1
    assert not any(DECISION_TAG in question.tags for question in developer.asked)
    delivery.github.pr.merge_at.assert_not_awaited()
    delivery.github.pr.comment.assert_not_awaited()
    remote = pygit2.Repository(str(delivery.github.repository.root / "origin"))
    assert str(remote.references[f"refs/heads/{delivery.pull.head}"].target) == delivery.pull.sha


def test_headless_decision_can_be_retried_interactively(conflicting_delivery: Delivery) -> None:
    delivery = conflicting_delivery
    resolver = FakeAdapter([DECISION])
    headless = Developer()
    with pytest.raises(FlowStopped, match="decision"):
        delivery.run(headless, resolver=sdk_resolver(resolver))

    worktree = resolver.sessions[0].job.cwd
    repo = pygit2.Repository(str(worktree))
    assert repo.state() == pygit2.enums.RepositoryState.MERGE
    abort = f"git -C {shlex.quote(str(worktree))} merge --abort"
    instructions = next(message for message in headless.messages if DECISION_QUESTION in message)
    assert instructions.index(f"`{abort}`") < instructions.index(f"`fugue merge {M}`")
    subprocess.run(shlex.split(abort), check=True, timeout=10)

    developer = Developer(decision_answer="Stop")
    with pytest.raises(FlowStopped, match="stays pending"):
        delivery.run(developer, resolver=sdk_resolver(FakeAdapter([DECISION])))

    assert DECISION_QUESTION in developer.questions
    delivery.github.pr.merge_at.assert_not_awaited()
    remote = pygit2.Repository(str(delivery.github.repository.root / "origin"))
    assert str(remote.references[f"refs/heads/{delivery.pull.head}"].target) == delivery.pull.sha


def test_second_context_request_goes_through_lookup(conflicting_delivery: Delivery) -> None:
    delivery = conflicting_delivery
    add_parent(delivery)
    adapter = FakeAdapter(
        iter_responses(f"## Needs context\n\n- #{FIRST}", f"## Needs context\n\n- #{SECOND}")
    )
    lookup = FakeAdapter(["## Not found"])

    with pytest.raises(FlowStopped, match="decision"):
        delivery.run(Developer(), resolver=sdk_resolver(adapter), lookup=sdk_lookup(lookup))

    assert f"The resolver asked for the tickets #{SECOND} again" in lookup.sessions[0].job.input
    assert delivery.github.issue.get.await_args_list == [call(M), call(FIRST), call(1)]
    assert len(adapter.sessions) == 2


@pytest.mark.parametrize("source", ["developer", "ticket", "ticket_written"])
def test_second_context_request_stop_leaves_conflict_to_developer(
    conflicting_delivery: Delivery, source: str
) -> None:
    delivery = conflicting_delivery
    add_parent(delivery)
    adapter = FakeAdapter(
        iter_responses(f"## Needs context\n\n- #{FIRST}", f"## Needs context\n\n- #{SECOND}")
    )
    quote = "Stop and leave the conflict to the developer"
    if source != "developer":
        delivery.tickets[1] = delivery.tickets[1].model_copy(
            update={"body": f"## Solution\n\n{quote}"}
        )
    answer = quote if source == "ticket_written" else "2"
    lookup = FakeAdapter(
        [f"## Found in a parent\n\n**Ticket:** #1\n**Answer:** {answer}\n**Quote:** {quote}"]
        if source != "developer"
        else ["## Not found"]
    )
    developer = Developer(decision_answer="Stop and leave the conflict to the developer")

    with pytest.raises(FlowStopped, match="stays pending"):
        delivery.run(developer, resolver=sdk_resolver(adapter), lookup=sdk_lookup(lookup))

    assert len(adapter.sessions) == 2
    assert len(lookup.sessions) == 1
    assert any(DECISION_TAG in question.tags for question in developer.asked) == (
        source == "developer"
    )
    repo = pygit2.Repository(str(adapter.sessions[-1].job.cwd))
    assert repo.state() == pygit2.enums.RepositoryState.MERGE
    assert str(repo.head.target) == delivery.pull.sha
    delivery.github.pr.merge_at.assert_not_awaited()


def test_fetch_then_decision(conflicting_delivery: Delivery) -> None:
    delivery = conflicting_delivery
    adapter = FakeAdapter(iter_responses(f"## Needs context\n\n- #{FIRST}", DECISION))
    developer = Developer()
    with pytest.raises(FlowStopped, match="decision"):
        delivery.run(developer, resolver=sdk_resolver(adapter))

    assert any(DECISION_QUESTION in message for message in developer.messages)
    assert delivery.github.issue.get.await_args_list == [call(M), call(FIRST)]
    assert f"# Ticket #{FIRST}" in adapter.sessions[1].job.input


def test_merge_command_auto_asks_approval(merge_cli: CliRunner, delivery: Delivery) -> None:
    result = merge_cli.invoke(app, ["merge", str(M), "--auto"], input="yes\n")

    assert result.exit_code == 0, result.output
    assert APPROVAL in result.output
    delivery.github.pr.merge_at.assert_awaited_once_with(PULL, HEAD)


def test_merge_command_without_input(merge_cli: CliRunner, delivery: Delivery) -> None:
    result = merge_cli.invoke(app, ["merge", str(M), "--auto"], input="")

    assert result.exit_code == 1, result.output
    assert APPROVAL in result.output
    assert "no answer was given" in result.output
    delivery.github.pr.merge_at.assert_not_awaited()
    assert delivery.pull.state == "open"


def test_merge_command_refusal(merge_cli: CliRunner, delivery: Delivery) -> None:
    delivery.parent = delivery.tickets[M]

    result = merge_cli.invoke(app, ["merge", str(FIRST), "--auto"], input="")

    assert result.exit_code == 1, result.output
    assert f"#{FIRST} is a unit of Feature #{M}" in result.output
    delivery.github.pr.merge_at.assert_not_awaited()
    delivery.assert_no_ticket_writes()


def test_only_delivery_merges() -> None:
    core = Path(__file__).resolve().parents[1] / "src" / "fugue" / "core"
    for path in core.rglob("*.py"):
        if path.is_relative_to(core / "flow") or path.is_relative_to(core / "work" / "delivery"):
            continue
        assert "MergeApprovedHead" not in path.read_text(encoding="utf-8"), path


def test_merge_command_without_input_or_auto(merge_cli: CliRunner, delivery: Delivery) -> None:
    result = merge_cli.invoke(app, ["merge", str(M)], input="")

    assert result.exit_code == 1, result.output
    assert "Continue with “Lock the branch”?" in result.output
    assert "no answer was given" in result.output
    assert APPROVAL not in result.output
    delivery.github.pr.merge_at.assert_not_awaited()
    assert delivery.pull.state == "open"


def test_merge_command_declined(merge_cli: CliRunner, delivery: Delivery) -> None:
    result = merge_cli.invoke(app, ["merge", str(M), "--auto"], input="no\n")

    assert result.exit_code == 1, result.output
    assert f"Pull request #{PULL} was left open" in result.output
    delivery.github.pr.merge_at.assert_not_awaited()
    assert delivery.pull.state == "open"


def test_merge_command_already_delivered(merge_cli: CliRunner, delivery: Delivery) -> None:
    first = merge_cli.invoke(app, ["merge", str(M), "--auto"], input="yes\n")
    assert first.exit_code == 0, first.output
    previous_writes = list(delivery.writes)

    result = merge_cli.invoke(app, ["merge", str(M), "--auto"], input="")

    assert result.exit_code == 0, result.output
    assert ALREADY_DELIVERED in result.output
    assert delivery.writes == previous_writes
    delivery.github.pr.merge_at.assert_awaited_once_with(PULL, HEAD)


def test_merge_command_quiet(merge_cli: CliRunner, delivery: Delivery) -> None:
    result = merge_cli.invoke(app, ["merge", str(M), "--quiet", "--auto"], input="yes\n")

    assert result.exit_code == 0, result.output
    assert APPROVAL in result.output
    assert f"Closed #{FIRST}" not in result.output
    assert f"✓ Folt-CLI/fugue#{M}" in result.output.splitlines()[-1]
    delivery.github.pr.merge_at.assert_awaited_once_with(PULL, HEAD)


def test_merge_screen_closed_at_approval(delivery: Delivery) -> None:
    config = delivery.config.model_copy(update={"auto": True})
    screen = WorkApp(DeliveryFlow(delivery.github, config), M)

    async def close_at_approval() -> None:
        async with screen.run_test() as pilot:
            async with asyncio.timeout(5):
                while not screen.query_one(ActionWindow).waiting:
                    await pilot.pause()
            assert screen.title == f"fugue merge #{M}"
            assert delivery.lock.holder() is not None

    asyncio.run(close_at_approval())

    delivery.github.pr.merge_at.assert_not_awaited()
    assert delivery.pull.state == "open"
    assert delivery.lock.holder() is None


def test_delivers_m(delivery: Delivery) -> None:
    developer = Developer()

    result = delivery.run(developer)

    assert result.ticket.number == M
    assert result.pull is not None
    assert result.pull == delivery.pull
    assert result.pull.state == "merged"
    assert developer.questions.count(APPROVAL) == 1
    approval = next(question for question in developer.asked if question.text == APPROVAL)
    assert f"\\#{LEFT_OUT}" in approval.body
    delivery.github.pr.comment.assert_awaited_once_with(
        PULL, f"The developer approved the merge of head `{HEAD}` into `develop`."
    )
    delivery.github.pr.merge_at.assert_awaited_once_with(PULL, HEAD)
    delivery.github.pr.merged_head.assert_awaited_once_with(PULL)
    assert delivery.writes == [
        (FIRST, "Disposition", "Developed"),
        (FIRST,),
        (SECOND, "Disposition", "Developed"),
        (SECOND,),
        (M, "Disposition", "Merged"),
        (M,),
    ]
    assert delivery.lock.holder() is None


def test_delivers_m_closed_by_merge(delivery: Delivery) -> None:
    delivery.status[M] = delivery.config.started_status

    def merge_and_close(number: int, sha: str) -> None:
        delivery.merge(number, sha)
        delivery.tickets[M] = delivery.tickets[M].model_copy(
            update={"state": "closed", "state_reason": "completed"}
        )

    delivery.github.pr.merge_at.side_effect = merge_and_close

    result = delivery.run(Developer())

    assert result.pull == delivery.pull
    assert delivery.pull.state == "merged"
    delivery.github.pr.merge_at.assert_awaited_once_with(PULL, HEAD)
    assert delivery.writes == [
        (FIRST, "Disposition", "Developed"),
        (FIRST,),
        (SECOND, "Disposition", "Developed"),
        (SECOND,),
        (M, "Status", delivery.config.done_status),
        (M, "Disposition", "Merged"),
    ]
    assert delivery.github.issue.close.await_args_list == [call(FIRST), call(SECOND)]


def test_delivers_standalone_unit(delivery: Delivery) -> None:
    delivery.pull = delivery.pull.model_copy(update={"head": f"task/{FIRST}-ticket-{FIRST}"})

    result = delivery.run(Developer(), number=FIRST)

    assert result.ticket.number == FIRST
    assert result.pull == delivery.pull
    delivery.github.pr.for_delivery.assert_awaited_once_with(f"task/{FIRST}-")
    delivery.github.pr.merge_at.assert_awaited_once_with(PULL, HEAD)
    delivery.github.issue.sub_issues.assert_not_awaited()
    assert delivery.writes == [(FIRST, "Disposition", "Merged"), (FIRST,)]


def test_unfinished_unit_refused_before_question(delivery: Delivery) -> None:
    delivery.status[SECOND] = delivery.config.started_status
    developer = Developer()

    with pytest.raises(FlowError, match=rf"units that are not .*#{SECOND}"):
        delivery.run(developer)

    assert APPROVAL not in developer.questions
    delivery.github.pr.merge_at.assert_not_awaited()
    delivery.assert_no_ticket_writes()
    assert delivery.lock.holder() is None


def test_live_lock_refused(delivery: Delivery) -> None:
    delivery.lock.take("unit-run")
    holder = delivery.lock.holder()

    with pytest.raises(FlowError, match="being worked by run unit-run"):
        delivery.run(Developer())

    assert holder is not None
    assert delivery.lock.holder() == holder
    delivery.github.pr.for_delivery.assert_not_awaited()


def test_dead_lock_taken_only_on_yes(delivery: Delivery, monkeypatch: pytest.MonkeyPatch) -> None:
    delivery.lock.take("dead-run")
    holder = delivery.lock.holder()
    monkeypatch.setattr(LockHolder, "alive", property(lambda self: False))

    with pytest.raises(FlowStopped, match="locked by a run that is gone"):
        delivery.run(Developer(decline="Take the lock over?"))

    assert holder is not None
    assert delivery.lock.holder() == holder
    delivery.github.pr.for_delivery.assert_not_awaited()

    def check_lock() -> None:
        new_holder = delivery.lock.holder()
        assert new_holder is not None
        assert new_holder.run_id != holder.run_id

    result = delivery.run(Developer(on_approval=check_lock))
    assert result.pull is not None and result.pull.state == "merged"
    assert delivery.lock.holder() is None


def test_auto_still_asks_approval(delivery: Delivery) -> None:
    developer = Developer()

    delivery.run(developer, auto=True)

    assert developer.questions == [APPROVAL]


@pytest.mark.parametrize("decline", [APPROVAL, MERGE_CHECKPOINT], ids=["approval", "checkpoint"])
def test_stop_before_merge_changes_nothing(delivery: Delivery, decline: str) -> None:
    with pytest.raises(FlowStopped):
        delivery.run(Developer(decline=decline))

    assert delivery.pull.state == "open"
    delivery.github.pr.merge_at.assert_not_awaited()
    delivery.assert_no_ticket_writes()
    assert delivery.lock.holder() is None


@pytest.mark.parametrize("number", [FIRST, M], ids=["unit-of-m", "other-type"])
def test_refused_kind_takes_no_lock(delivery: Delivery, number: int) -> None:
    delivery.parent = delivery.tickets[M]
    delivery.tickets[M] = ticket(M, "Epic")
    reason = "is a unit of Feature" if number == FIRST else "is of type Epic"

    with pytest.raises(FlowError, match=reason):
        delivery.run(Developer(), number=number)

    assert not (delivery.github.repository.shared_git_dir / "fugue" / "locks").exists()
    delivery.github.pr.for_delivery.assert_not_awaited()


def test_no_pull_request(delivery: Delivery) -> None:
    delivery.github.pr.for_delivery.side_effect = GitHubError("no pull request to deliver")

    with pytest.raises(GitHubError, match="no pull request to deliver"):
        delivery.run(Developer())

    delivery.github.pr.merge_at.assert_not_awaited()
    delivery.assert_no_ticket_writes()
    assert delivery.lock.holder() is None


def test_closes_merged_pull_request(delivery: Delivery) -> None:
    delivery.merge(PULL, HEAD)
    developer = Developer()

    result = delivery.run(developer, auto=True)

    assert result.pull == delivery.pull
    assert developer.questions == []
    delivery.github.pr.checks.assert_not_awaited()
    delivery.github.pr.comment.assert_not_awaited()
    delivery.github.pr.merge_at.assert_not_awaited()
    delivery.github.pr.merged_head.assert_not_awaited()
    assert delivery.github.issue.close.await_args_list == [call(FIRST), call(SECOND), call(M)]
    assert delivery.lock.holder() is None
    assert ALREADY_DELIVERED not in developer.messages


def test_merged_with_unfinished_unit_refused(delivery: Delivery) -> None:
    delivery.merge(PULL, HEAD)
    delivery.status[SECOND] = delivery.config.started_status

    with pytest.raises(FlowError, match=rf"units that are not .*#{SECOND}"):
        delivery.run(Developer(), auto=True)

    delivery.assert_no_ticket_writes()


@pytest.mark.parametrize("already_merged", [True, False], ids=["already-merged", "just-merged"])
@pytest.mark.parametrize("number", [M, FIRST], ids=["m", "standalone"])
def test_unit_no_longer_done_at_closing_checkpoint(
    delivery: Delivery, already_merged: bool, number: int
) -> None:
    if number == FIRST:
        delivery.pull = delivery.pull.model_copy(update={"head": f"task/{FIRST}-ticket-{FIRST}"})
    if already_merged:
        delivery.merge(PULL, HEAD)
    unit = SECOND if number == M else FIRST

    def change_status() -> None:
        delivery.status[unit] = delivery.config.started_status

    developer = Developer(on_close=change_status)
    reason = rf"units that are not .*#{unit}" if number == M else rf"#{unit} is not"
    with pytest.raises(FlowError, match=reason):
        delivery.run(developer, number=number)

    assert developer.questions[-1] == CLOSE_CHECKPOINT
    assert delivery.pull.state == "merged"
    delivery.assert_no_ticket_writes()
    assert delivery.lock.holder() is None


@pytest.mark.parametrize("already_merged", [True, False], ids=["already-merged", "just-merged"])
@pytest.mark.parametrize(
    "live_units",
    [(FIRST, SECOND, NEW_UNIT), (FIRST,), (FIRST, NEW_UNIT)],
    ids=["unit-added", "unit-removed", "unit-replaced"],
)
def test_counted_units_changed_at_closing_checkpoint(
    delivery: Delivery, already_merged: bool, live_units: tuple[int, ...]
) -> None:
    if already_merged:
        delivery.merge(PULL, HEAD)
    delivery.tickets[NEW_UNIT] = ticket(NEW_UNIT, "Task")
    delivery.status[NEW_UNIT] = delivery.config.done_status

    def change_units() -> None:
        delivery.github.issue.sub_issues.side_effect = None
        delivery.github.issue.sub_issues.return_value = [
            delivery.tickets[number] for number in (*live_units, LEFT_OUT)
        ]

    developer = Developer(on_close=change_units)
    with pytest.raises(FlowError, match=rf"The counted units of #{M} changed before closing"):
        delivery.run(developer)

    assert developer.questions[-1] == CLOSE_CHECKPOINT
    assert delivery.pull.state == "merged"
    delivery.assert_no_ticket_writes()
    assert delivery.lock.holder() is None


def test_rerun_closes_only_what_is_left(delivery: Delivery) -> None:
    def close(number: int) -> None:
        if number == SECOND:
            raise GitHubError("close failed")
        delivery.close(number)

    delivery.github.issue.close.side_effect = close
    with pytest.raises(FlowError, match=rf"Closing stopped at #{SECOND}: close failed"):
        delivery.run(Developer(), auto=True)

    delivery.github.issue.close.side_effect = delivery.close
    previous_writes = len(delivery.writes)
    developer = Developer()

    delivery.run(developer, auto=True)

    assert delivery.writes[previous_writes:] == [(SECOND,), (M, "Disposition", "Merged"), (M,)]
    assert developer.questions == []
    delivery.github.pr.merge_at.assert_awaited_once_with(PULL, HEAD)


def test_rerun_before_merge_asks_again(delivery: Delivery) -> None:
    stopped = Developer(decline=MERGE_CHECKPOINT)
    with pytest.raises(FlowStopped):
        delivery.run(stopped)

    assert stopped.questions[-2:] == [APPROVAL, MERGE_CHECKPOINT]
    developer = Developer()

    delivery.run(developer, auto=True)

    assert developer.questions == [APPROVAL]
    delivery.github.pr.merge_at.assert_awaited_once_with(PULL, HEAD)
    delivery.github.issue.close.assert_awaited_with(M)


def test_rerun_after_delivery_changes_nothing(delivery: Delivery) -> None:
    delivery.run(Developer(), auto=True)
    previous_writes = list(delivery.writes)
    developer = Developer()

    delivery.run(developer, auto=True)

    assert ALREADY_DELIVERED in developer.messages
    assert developer.questions == []
    assert delivery.writes == previous_writes
    delivery.github.pr.comment.assert_awaited_once()
    delivery.github.pr.merge_at.assert_awaited_once_with(PULL, HEAD)


@pytest.mark.parametrize("read", ["issue", "project"])
def test_rerun_reports_when_delivery_cannot_be_verified(delivery: Delivery, read: str) -> None:
    delivery.run(Developer(), auto=True)
    previous_writes = list(delivery.writes)
    developer = Developer()
    timeout = RequestTimeout(ReadTimeout("", request=Request("GET", URL)))

    if read == "issue":

        def get(number: int) -> Ticket:
            if number == SECOND and "Nothing was left to close" in developer.messages:
                raise timeout
            return delivery.tickets[number]

        delivery.github.issue.get.side_effect = get
    else:

        def item(number: int, *, columns: tuple[str, ...]) -> ProjectItem:
            if number == SECOND and columns == ("Disposition",):
                raise timeout
            return delivery.item(number, columns=columns)

        delivery.github.project.item.side_effect = item

    with pytest.raises(
        FlowError, match=rf"Delivery completion could not be verified for #{SECOND}: RequestTimeout"
    ):
        delivery.run(developer, auto=True)

    assert "Nothing was left to close" in developer.messages
    assert ALREADY_DELIVERED not in developer.messages
    assert delivery.writes == previous_writes
    assert delivery.lock.holder() is None


@pytest.mark.parametrize(
    ("state_reason", "disposition", "already_delivered"),
    [
        ("not_planned", "", False),
        ("not_planned", "Merged", False),
        ("completed", "Withdrawn", False),
        ("completed", "Merged", True),
    ],
)
def test_reports_delivery_of_closed_standalone_unit(
    delivery: Delivery, state_reason: str, disposition: str, already_delivered: bool
) -> None:
    delivery.pull = delivery.pull.model_copy(update={"head": f"task/{FIRST}-ticket-{FIRST}"})
    delivery.merge(PULL, HEAD)
    delivery.tickets[FIRST] = delivery.tickets[FIRST].model_copy(
        update={"state": "closed", "state_reason": state_reason}
    )
    delivery.dispositions[FIRST] = disposition
    developer = Developer()

    delivery.run(developer, number=FIRST, auto=True)

    delivery.assert_no_ticket_writes()
    assert (f"#{FIRST} is already delivered" in developer.messages) == already_delivered


def test_closed_counted_unit_with_other_disposition_is_not_reported_delivered(
    delivery: Delivery,
) -> None:
    delivery.run(Developer(), auto=True)
    delivery.dispositions[FIRST] = "Withdrawn"
    previous_writes = list(delivery.writes)
    developer = Developer()

    delivery.run(developer, auto=True)

    assert delivery.writes == previous_writes
    assert ALREADY_DELIVERED not in developer.messages


def test_merged_into_other_branch_refused(delivery: Delivery) -> None:
    delivery.pull = delivery.pull.model_copy(update={"base": "main"})
    delivery.merge(PULL, HEAD)

    with pytest.raises(FlowError, match="not confirmed merged into develop"):
        delivery.run(Developer(), auto=True)

    delivery.assert_no_ticket_writes()


def test_merged_with_missing_disposition_refused(delivery: Delivery) -> None:
    delivery.merge(PULL, HEAD)
    delivery.github.project.fields.return_value = [
        project_field(1, "Disposition", "Developed"),
        project_field(2, "Status", delivery.config.done_status),
    ]

    with pytest.raises(FlowError, match="Merged"):
        delivery.run(Developer(), auto=True)

    delivery.assert_no_ticket_writes()


def test_merged_closed_unit_gets_disposition(delivery: Delivery) -> None:
    delivery.merge(PULL, HEAD)
    for number in (FIRST, SECOND, M):
        delivery.tickets[number] = delivery.tickets[number].model_copy(update={"state": "closed"})
    delivery.dispositions.update({SECOND: "Developed", M: "Merged"})
    developer = Developer()

    delivery.run(developer, auto=True)

    assert delivery.writes == [(FIRST, "Disposition", "Developed")]
    assert ALREADY_DELIVERED not in developer.messages


def test_steps_follow_run_order(delivery: Delivery) -> None:
    steps = DeliveryFlow(delivery.github, delivery.config).steps()

    assert [step.name for step in steps][-3:] == [
        "Ask for merge approval",
        "Merge the pull request",
        "Close the delivered tickets",
    ]


def test_renamed_m_found_by_prefix(delivery: Delivery) -> None:
    delivery.tickets[M] = delivery.tickets[M].model_copy(update={"title": "New title"})

    def check_lock() -> None:
        assert delivery.lock.holder() is not None

    result = delivery.run(Developer(on_approval=check_lock))

    delivery.github.pr.for_delivery.assert_awaited_once_with(f"feature/{M}-")
    assert result.pull is not None and result.pull.state == "merged"
    assert list(delivery.dispositions) == [FIRST, SECOND, M]
    assert delivery.lock.holder() is None
    assert not list((delivery.github.repository.shared_git_dir / "fugue" / "locks").glob("*.lock"))


def test_renamed_m_refuses_live_lock_on_pull_request_branch(delivery: Delivery) -> None:
    delivery.lock.take("unit-run")
    holder = delivery.lock.holder()
    delivery.tickets[M] = delivery.tickets[M].model_copy(update={"title": "New title"})
    developer = Developer()

    with pytest.raises(FlowError, match=rf"{delivery.pull.head} is being worked by run unit-run"):
        delivery.run(developer)

    assert holder is not None
    assert delivery.lock.holder() == holder
    renamed_lock = BranchLock(delivery.github.repository, f"feature/{M}-new-title")
    assert renamed_lock.holder() is None
    assert APPROVAL not in developer.questions
    delivery.github.pr.merge_at.assert_not_awaited()
    delivery.assert_no_ticket_writes()


def test_approval_uses_base_validated_during_readiness(delivery: Delivery) -> None:
    delivery.pull = delivery.pull.model_copy(update={"base": "main"})

    def find_pull(prefix: str) -> PullRequest:
        found = delivery.pull
        delivery.pull = found.model_copy(update={"base": "develop"})
        return found

    delivery.github.pr.for_delivery.side_effect = find_pull
    developer = Developer()

    result = delivery.run(developer)

    approval = next(question for question in developer.asked if question.text == APPROVAL)
    assert "Base branch develop" in approval.body
    delivery.github.pr.comment.assert_awaited_once_with(
        PULL, f"The developer approved the merge of head `{HEAD}` into `develop`."
    )
    delivery.github.pr.merge_at.assert_awaited_once_with(PULL, HEAD)
    assert result.pull is not None and result.pull.state == "merged"


def test_unit_not_done_after_approval(delivery: Delivery) -> None:
    def change_status() -> None:
        delivery.status[SECOND] = delivery.config.started_status

    with pytest.raises(FlowError, match=rf"units that are not .*#{SECOND}"):
        delivery.run(Developer(on_approval=change_status))

    delivery.github.pr.merge_at.assert_not_awaited()
    delivery.assert_no_ticket_writes()
    assert delivery.lock.holder() is None


@pytest.mark.parametrize("write", ["comment", "merge", "close"])
def test_failed_write_releases_lock(delivery: Delivery, write: str) -> None:
    failure = GitHubError(f"{write} failed")
    error: type[FlowError] | type[GitHubError]
    if write == "close":

        def close(number: int) -> None:
            if number == SECOND:
                raise failure
            delivery.close(number)

        delivery.github.issue.close.side_effect = close
        error = FlowError
        reason = (
            rf"Closing stopped at #{SECOND}: close failed\. "
            rf"Closed: #{FIRST}\. Left: #{SECOND}, #{M}"
        )
    else:
        operation = (
            delivery.github.pr.comment if write == "comment" else delivery.github.pr.merge_at
        )
        operation.side_effect = failure
        error = GitHubError
        reason = str(failure)

    with pytest.raises(error, match=reason):
        delivery.run(Developer())

    if write == "close":
        assert delivery.pull.state == "merged"
        assert delivery.github.issue.close.await_args_list == [call(FIRST), call(SECOND)]
        assert delivery.tickets[FIRST].state == "closed"
        assert delivery.tickets[SECOND].state == delivery.tickets[M].state == "open"
        assert M not in delivery.dispositions
    else:
        assert delivery.pull.state == "open"
        delivery.assert_no_ticket_writes()
    assert delivery.lock.holder() is None


CLEAN_REVIEW = "## Blocking\n\nNone."
BLOCKING_FINDING = "The quote does not settle Which behavior should the merge preserve?"
BLOCKING_REVIEW = f"## Blocking\n\n- {BLOCKING_FINDING}"


def sdk_reviewer(adapter: FakeAdapter) -> SdkMergeReviewer:
    return SdkMergeReviewer(AgentRunner({"codex": adapter}), Prompts())


def test_review_without_finding_continues(
    conflicting_delivery: Delivery, stop_at_push: None
) -> None:
    resolver = FakeAdapter(iter_responses("## Resolved"))
    reviewer = FakeAdapter([CLEAN_REVIEW])

    with pytest.raises(RepositoryError, match="stopped at push"):
        conflicting_delivery.run(
            Developer(), resolver=sdk_resolver(resolver), reviewer=sdk_reviewer(reviewer)
        )

    assert len(resolver.sessions) == len(reviewer.sessions) == 1
    job = reviewer.sessions[0].job
    assert job.access.value == "read_only"
    assert not job.servers
    assert "+resolved\n" in job.input


def test_unreadable_review_stops_before_push(conflicting_delivery: Delivery) -> None:
    resolver = FakeAdapter(iter_responses("## Resolved"))
    reviewer = FakeAdapter(["### Blocking\n\n- The resolution drops validation."])

    with pytest.raises(AgentError, match="a single non-empty ## Blocking section"):
        conflicting_delivery.run(
            Developer(), resolver=sdk_resolver(resolver), reviewer=sdk_reviewer(reviewer)
        )

    remote = pygit2.Repository(str(conflicting_delivery.github.repository.root / "origin"))
    head = remote.references[f"refs/heads/{conflicting_delivery.pull.head}"].target
    assert str(head) == conflicting_delivery.pull.sha
    conflicting_delivery.github.pr.merge_at.assert_not_awaited()


def test_blocking_finding_starts_fix_round(
    conflicting_delivery: Delivery, stop_at_push: None
) -> None:
    resolver = FakeAdapter(iter_responses("## Resolved", "## Resolved\n\n- a.txt: Fixed."))
    reviewer = FakeAdapter(iter_responses(BLOCKING_REVIEW, CLEAN_REVIEW))

    with pytest.raises(RepositoryError, match="stopped at push"):
        conflicting_delivery.run(
            Developer(), resolver=sdk_resolver(resolver), reviewer=sdk_reviewer(reviewer)
        )

    assert BLOCKING_FINDING in resolver.sessions[1].job.input
    assert "## Theirs" in resolver.sessions[1].job.input
    repo = pygit2.Repository(str(resolver.sessions[0].job.cwd))
    head = repo.head.peel(pygit2.Commit)
    assert head.parent_ids == [
        pygit2.Oid(hex=conflicting_delivery.pull.sha),
        repo.lookup_reference("refs/remotes/origin/develop").target,
    ]
    record = SettlementRecord.parse(head.message)
    assert record is not None
    assert record.files == (("a.txt", "Fixed."),)
    assert [session.job.name for session in reviewer.sessions] == ["reviewer", "reviewer 2"]


def test_third_blocking_finding_stops(conflicting_delivery: Delivery) -> None:
    delivery = conflicting_delivery
    resolver = FakeAdapter(iter_responses("## Resolved", "## Resolved", "## Resolved"))
    reviewer = FakeAdapter(iter_responses(BLOCKING_REVIEW, BLOCKING_REVIEW, BLOCKING_REVIEW))

    with pytest.raises(FlowError, match=BLOCKING_FINDING):
        delivery.run(Developer(), resolver=sdk_resolver(resolver), reviewer=sdk_reviewer(reviewer))

    assert len(resolver.sessions) == len(reviewer.sessions) == 3
    delivery.github.pr.comment.assert_not_awaited()
    delivery.github.pr.merge_at.assert_not_awaited()
    remote = pygit2.Repository(str(delivery.github.repository.root / "origin"))
    assert str(remote.references[f"refs/heads/{delivery.pull.head}"].target) == delivery.pull.sha


def test_unsettled_quote_is_blocking(conflicting_delivery: Delivery, stop_at_push: None) -> None:
    add_parent(conflicting_delivery)
    resolver = FakeAdapter(iter_responses(DECISION, "## Resolved", "## Resolved"))
    reviewer = FakeAdapter(iter_responses(BLOCKING_REVIEW, CLEAN_REVIEW))

    with pytest.raises(RepositoryError, match="stopped at push"):
        conflicting_delivery.run(
            Developer(),
            resolver=sdk_resolver(resolver),
            reviewer=sdk_reviewer(reviewer),
            lookup=sdk_lookup(FakeAdapter([FOUND])),
        )

    review_input = reviewer.sessions[0].job.input
    assert "ticket #1" in review_input
    assert "Settled: Keep the base behavior" in review_input
    assert "Quote: Keep the base behavior." in review_input
    assert "The resolver recommended: Keep the branch behavior" in review_input
    assert BLOCKING_FINDING in resolver.sessions[-1].job.input


def test_rejected_ticket_answer_goes_to_developer(
    conflicting_delivery: Delivery, stop_at_push: None
) -> None:
    add_parent(conflicting_delivery)
    resolver = FakeAdapter(iter_responses(DECISION, "## Resolved", DECISION, "## Resolved"))
    reviewer = FakeAdapter(iter_responses(BLOCKING_REVIEW, CLEAN_REVIEW))
    lookup = FakeAdapter([FOUND])
    developer = Developer(decision_answer="Keep the branch behavior")

    with pytest.raises(RepositoryError, match="stopped at push"):
        conflicting_delivery.run(
            developer,
            resolver=sdk_resolver(resolver),
            reviewer=sdk_reviewer(reviewer),
            lookup=sdk_lookup(lookup),
        )

    first_review, second_review = [session.job.input for session in reviewer.sessions]
    assert "Superseded" not in first_review
    assert "Superseded answer. Current choice: Keep the branch behavior" in second_review
    assert "Quote: Keep the base behavior." in second_review
    assert len(lookup.sessions) == 1
    assert developer.questions.count(DECISION_QUESTION) == 1
    repo = pygit2.Repository(str(resolver.sessions[-1].job.cwd))
    record = SettlementRecord.parse(repo.head.peel(pygit2.Commit).message)
    assert record is not None
    assert [decision.source for decision in record.decisions] == [
        AnswerSource.TICKET,
        AnswerSource.DEVELOPER,
    ]


@pytest.mark.parametrize("blocking", [False, True])
def test_reviewer_decision_is_answered_like_any_decision(
    conflicting_delivery: Delivery, blocking: bool, stop_at_push: None
) -> None:
    add_parent(conflicting_delivery)
    resolver = FakeAdapter(
        iter_responses("## Resolved", "## Resolved", "## Resolved", "## Resolved")
    )
    review = BLOCKING_REVIEW if blocking else CLEAN_REVIEW
    reviewer = FakeAdapter(
        iter_responses(f"{review}\n\n{DECISION}", BLOCKING_REVIEW, BLOCKING_REVIEW, CLEAN_REVIEW)
    )
    lookup = FakeAdapter(["## Not found"])
    developer = Developer(decision_answer="Keep the branch behavior")

    expected = BLOCKING_FINDING if blocking else "stopped at push"
    with pytest.raises(FlowError if blocking else RepositoryError, match=expected):
        conflicting_delivery.run(
            developer,
            resolver=sdk_resolver(resolver),
            reviewer=sdk_reviewer(reviewer),
            lookup=sdk_lookup(lookup),
        )

    assert len(lookup.sessions) == 1
    assert developer.questions.count(DECISION_QUESTION) == 1
    assert len(resolver.sessions) == (3 if blocking else 4)
    assert "Source: the developer" in resolver.sessions[1].job.input
    assert (BLOCKING_FINDING in resolver.sessions[1].job.input) == blocking


def test_headless_reviewer_decision_stops_after_commit(conflicting_delivery: Delivery) -> None:
    resolver = FakeAdapter(iter_responses("## Resolved"))
    reviewer = FakeAdapter([f"{CLEAN_REVIEW}\n\n{DECISION}"])
    developer = Developer()

    with pytest.raises(FlowStopped, match="decision"):
        conflicting_delivery.run(
            developer, resolver=sdk_resolver(resolver), reviewer=sdk_reviewer(reviewer)
        )

    instructions = next(message for message in developer.messages if DECISION_QUESTION in message)
    assert "fugue merge" in instructions
    assert "merge --abort" not in instructions
    conflicting_delivery.github.pr.merge_at.assert_not_awaited()


@pytest.fixture
def stop_at_push(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Commits, "push", AsyncMock(side_effect=RepositoryError("stopped at push")))


def delivery_origin(delivery: Delivery) -> pygit2.Repository:
    return pygit2.Repository(str(delivery.github.repository.root / "origin"))


def origin_head(delivery: Delivery) -> str:
    return str(delivery_origin(delivery).references[f"refs/heads/{delivery.pull.head}"].target)


def report_push(
    delivery: Delivery,
    monkeypatch: pytest.MonkeyPatch,
    *,
    after_push: Callable[[], None] | None = None,
) -> list[str]:
    push = Commits.push
    pushed: list[str] = []

    async def push_and_report(commits: Commits, branch: str, **kwargs: str) -> None:
        await push(commits, branch, **kwargs)
        sha = origin_head(delivery)
        pushed.append(sha)
        delivery.pull = delivery.pull.model_copy(update={"sha": sha, "mergeable": True})
        delivery.github.pr.merged_head.return_value = sha
        if after_push is not None:
            after_push()

    monkeypatch.setattr(Commits, "push", push_and_report)
    return pushed


def advance_base(delivery: Delivery) -> pygit2.Oid:
    origin = delivery_origin(delivery)
    ref = f"refs/heads/{delivery.pull.base}"
    tip = origin.references[ref].peel(pygit2.Commit).id
    new_tip = add_commit(origin, ref, [tip], "Moved base", {"a.txt": f"{tip}\n".encode()})
    delivery.pull = delivery.pull.model_copy(update={"mergeable": False})
    return new_tip


def test_resolved_head_is_pushed_without_force(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = conflicting_delivery
    pushed = report_push(delivery, monkeypatch)
    resolver = FakeAdapter(iter_responses("## Resolved"))

    with pytest.raises(FlowStopped, match="left open"):
        delivery.run(Developer(decline=APPROVAL), resolver=sdk_resolver(resolver))

    assert pushed == [origin_head(delivery)]
    repo = pygit2.Repository(str(resolver.sessions[0].job.cwd))
    assert pushed == [str(repo.head.target)]
    delivery.github.pr.checks.assert_awaited_once_with(PULL, sha=pushed[0])


def test_push_refused_when_origin_moved(conflicting_delivery: Delivery) -> None:
    delivery = conflicting_delivery
    moved: list[str] = []

    def advance_head(job: Job, count: int, message: str) -> str:
        sha = add_commit(
            delivery_origin(delivery),
            f"refs/heads/{delivery.pull.head}",
            [pygit2.Oid(hex=delivery.pull.sha)],
            "Concurrent change",
            {"a.txt": b"other\n"},
        )
        moved.append(str(sha))
        delivery.pull = delivery.pull.model_copy(update={"sha": str(sha)})
        return CLEAN_REVIEW

    reviewer = FakeAdapter(advance_head)
    resolver = FakeAdapter(iter_responses("## Resolved"))
    with pytest.raises(RepositoryError, match=r"push|refused"):
        delivery.run(Developer(), resolver=sdk_resolver(resolver), reviewer=sdk_reviewer(reviewer))

    assert moved == [origin_head(delivery)]
    repo = pygit2.Repository(str(resolver.sessions[0].job.cwd))
    assert len(repo.head.peel(pygit2.Commit).parents) == 2
    with pytest.raises(RepositoryError, match="diverged"):
        delivery.run(Developer())


def test_approval_asked_after_push(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = conflicting_delivery
    pushed = report_push(delivery, monkeypatch)

    def on_approval() -> None:
        assert pushed == [origin_head(delivery)]
        delivery.github.pr.checks.assert_awaited_once_with(PULL, sha=pushed[0])

    developer = Developer(on_approval=on_approval)
    delivery.run(developer, resolver=sdk_resolver(FakeAdapter(iter_responses("## Resolved"))))

    assert developer.questions.count(APPROVAL) == 1
    delivery.github.pr.merge_at.assert_awaited_once_with(PULL, pushed[0])


def test_stopped_before_push_resumes_at_review(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = conflicting_delivery
    add_parent(delivery)
    resolver = FakeAdapter(iter_responses(DECISION, "## Resolved"))
    lookup = FakeAdapter([FOUND])
    with monkeypatch.context() as patch:
        patch.setattr(Commits, "push", AsyncMock(side_effect=RepositoryError("push failed")))
        with pytest.raises(RepositoryError, match="push failed"):
            delivery.run(Developer(), resolver=sdk_resolver(resolver), lookup=sdk_lookup(lookup))
    repo = pygit2.Repository(str(resolver.sessions[-1].job.cwd))
    original = str(repo.head.target)

    pushed = report_push(delivery, monkeypatch)
    developer = Developer()
    unused_resolver = FakeAdapter([])
    unused_lookup = FakeAdapter([])
    reviewer = FakeAdapter([CLEAN_REVIEW])
    delivery.run(
        developer,
        resolver=sdk_resolver(unused_resolver),
        reviewer=sdk_reviewer(reviewer),
        lookup=sdk_lookup(unused_lookup),
    )

    assert pushed == [original]
    assert not unused_resolver.sessions
    assert not unused_lookup.sessions
    assert len(reviewer.sessions) == 1
    review_input = reviewer.sessions[0].job.input
    assert "Answered by: ticket #1" in review_input
    assert "Quote: Keep the base behavior." in review_input
    assert "The resolver recommended:" not in review_input
    assert APPROVAL in developer.questions


def test_resume_needs_record(conflicting_delivery: Delivery, stop_at_push: None) -> None:
    delivery = conflicting_delivery
    resolver = FakeAdapter(iter_responses("## Resolved"))
    with pytest.raises(RepositoryError, match="stopped at push"):
        delivery.run(Developer(), resolver=sdk_resolver(resolver))
    worktree = resolver.sessions[0].job.cwd
    asyncio.run(Commits(worktree).amend_merge("No record", ("a.txt",)))

    with pytest.raises(FlowError, match="settlement record"):
        delivery.run(Developer())


def test_base_moved_while_stopped_resolves_again(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = conflicting_delivery
    add_parent(delivery)
    resolver = FakeAdapter(iter_responses(DECISION, "## Resolved", DECISION, "## Resolved"))
    lookup = FakeAdapter(iter_responses(FOUND, FOUND))
    with monkeypatch.context() as patch:
        patch.setattr(Commits, "push", AsyncMock(side_effect=RepositoryError("push failed")))
        with pytest.raises(RepositoryError, match="push failed"):
            delivery.run(Developer(), resolver=sdk_resolver(resolver), lookup=sdk_lookup(lookup))
    repo = pygit2.Repository(str(resolver.sessions[0].job.cwd))
    old = repo.head.peel(pygit2.Commit).id
    base = advance_base(delivery)

    pushed = report_push(delivery, monkeypatch)
    delivery.run(Developer(), resolver=sdk_resolver(resolver), lookup=sdk_lookup(lookup))

    head = repo.head.peel(pygit2.Commit)
    assert head.parent_ids == [old, base]
    assert pushed == [str(head.id)]
    assert len(resolver.sessions) == 4
    assert len(lookup.sessions) == 2
    record = SettlementRecord.parse(head.message)
    assert record is not None
    assert [decision.quote for decision in record.decisions] == [
        "Keep the base behavior.",
        "Keep the base behavior.",
    ]


@pytest.mark.parametrize("fix", [False, True], ids=["clean-review", "fix-round"])
def test_review_covers_unpushed_resolution_when_base_moves(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch, fix: bool
) -> None:
    delivery = conflicting_delivery
    origin = delivery_origin(delivery)
    head_ref = f"refs/heads/{delivery.pull.head}"
    ours = origin.references[head_ref].peel(pygit2.Commit).id
    ours = add_commit(origin, head_ref, [ours], "Add branch file", {"b.txt": b"branch\n"})
    delivery.pull = delivery.pull.model_copy(update={"sha": str(ours)})
    add_parent(delivery)
    first_resolver = FakeAdapter(iter_responses(DECISION, "## Resolved\n\n- a.txt: Keep both."))
    with pytest.raises(AgentError, match="Blocking section"):
        delivery.run(
            Developer(),
            resolver=sdk_resolver(first_resolver),
            lookup=sdk_lookup(FakeAdapter([FOUND])),
            reviewer=sdk_reviewer(FakeAdapter(["### Blocking\n\nNone."])),
        )
    repo = pygit2.Repository(str(first_resolver.sessions[0].job.cwd))
    original = str(repo.head.target)
    base_ref = f"refs/heads/{delivery.pull.base}"
    base = origin.references[base_ref].peel(pygit2.Commit).id
    add_commit(origin, base_ref, [base], "Add base file", {"b.txt": b"base\n"})

    def resolve(job: Job, count: int, message: str) -> str:
        (job.cwd / "b.txt").write_text("resolved b\n")
        if BLOCKING_FINDING in job.input:
            assert "a.txt" in job.input
            (job.cwd / "a.txt").write_text("corrected a\n")
            return "## Resolved\n\n- a.txt: Correct the earlier resolution."
        return "## Resolved\n\n- b.txt: Settle the new conflict."

    pushed = report_push(delivery, monkeypatch)
    delivery.github.pr.commit_message.side_effect = lambda sha: (
        origin[sha].peel(pygit2.Commit).message
    )
    reviewer = FakeAdapter(iter_responses(*([BLOCKING_REVIEW] if fix else []), CLEAN_REVIEW))
    developer = Developer()
    delivery.run(
        developer, resolver=sdk_resolver(FakeAdapter(resolve)), reviewer=sdk_reviewer(reviewer)
    )

    review_input = reviewer.sessions[0].job.input
    assert f"Earlier local resolution {original[:7]}" in review_input
    assert "File: a.txt\n  How: Keep both." in review_input
    assert "Quote: Keep the base behavior." in review_input
    assert "diff --git a/a.txt b/a.txt" in review_input
    assert "diff --git a/b.txt b/b.txt" in review_input
    if fix:
        assert "+corrected a\n" in reviewer.sessions[1].job.input
    assert pushed == [origin_head(delivery)]
    head = origin[pushed[0]].peel(pygit2.Commit)
    if fix:
        assert head.tree["a.txt"].peel(pygit2.Blob).data == b"corrected a\n"
    record = SettlementRecord.parse(head.message)
    assert record is not None
    assert dict(record.files) == {
        "a.txt": "Correct the earlier resolution." if fix else "Keep both.",
        "b.txt": "Settle the new conflict.",
    }
    assert len(record.decisions) == 1
    assert record.decisions[0].quote == "Keep the base behavior."
    approval = next(question for question in developer.asked if question.text == APPROVAL)
    assert "\n".join(record.approval_lines()) in approval.body


def test_unreadable_carried_settlement_stops_delivery(
    conflicting_delivery: Delivery, stop_at_push: None
) -> None:
    delivery = conflicting_delivery
    resolver = FakeAdapter(iter_responses("## Resolved", "## Resolved"))
    with pytest.raises(RepositoryError, match="stopped at push"):
        delivery.run(Developer(), resolver=sdk_resolver(resolver))
    original = asyncio.run(
        Commits(resolver.sessions[0].job.cwd).amend_merge(
            "Merge develop\n\nSettlement record\n\nUnknown block", ()
        )
    )
    advance_base(delivery)
    reviewer = FakeAdapter([CLEAN_REVIEW])
    with pytest.raises(FlowError, match=rf"{original[:7]}.*settlement record"):
        delivery.run(Developer(), resolver=sdk_resolver(resolver), reviewer=sdk_reviewer(reviewer))
    assert not reviewer.sessions
    assert origin_head(delivery) == delivery.pull.sha


def test_failed_checks_stop_before_resolving_moved_base(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = conflicting_delivery

    def after_push() -> None:
        advance_base(delivery)

    pushed = report_push(delivery, monkeypatch, after_push=after_push)
    delivery.github.pr.checks.return_value = [
        Check(name="CI", status="completed", conclusion="failure")
    ]
    resolver = FakeAdapter(iter_responses("## Resolved", "## Resolved"))
    reviewer = FakeAdapter(iter_responses(CLEAN_REVIEW, CLEAN_REVIEW))

    with pytest.raises(FlowError, match="has failed checks: CI"):
        delivery.run(Developer(), resolver=sdk_resolver(resolver), reviewer=sdk_reviewer(reviewer))

    assert len(pushed) == len(resolver.sessions) == len(reviewer.sessions) == 1
    assert origin_head(delivery) == pushed[0]
    delivery.github.pr.checks.assert_awaited_once_with(PULL, sha=pushed[0])
    delivery.github.pr.merge_at.assert_not_awaited()


def test_conflict_after_push_with_same_base_stops(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = conflicting_delivery

    def after_push() -> None:
        delivery.pull = delivery.pull.model_copy(update={"mergeable": False})

    pushed = report_push(delivery, monkeypatch, after_push=after_push)
    resolver = FakeAdapter(iter_responses("## Resolved"))
    reviewer = FakeAdapter(iter_responses(CLEAN_REVIEW, CLEAN_REVIEW))

    with pytest.raises(FlowError, match=r"still reports conflicts.*base has not moved"):
        delivery.run(Developer(), resolver=sdk_resolver(resolver), reviewer=sdk_reviewer(reviewer))

    assert pushed == [origin_head(delivery)]
    assert len(resolver.sessions) == len(reviewer.sessions) == 1
    delivery.github.pr.checks.assert_awaited_once_with(PULL, sha=pushed[0])
    delivery.github.pr.comment.assert_not_awaited()
    delivery.github.pr.merge_at.assert_not_awaited()


def test_moved_base_starts_second_resolution(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = conflicting_delivery
    add_parent(delivery)
    moved: list[pygit2.Oid] = []

    def after_push() -> None:
        if not moved:
            moved.append(advance_base(delivery))

    pushed = report_push(delivery, monkeypatch, after_push=after_push)
    resolver = FakeAdapter(iter_responses(DECISION, "## Resolved", DECISION, "## Resolved"))
    lookup = FakeAdapter(iter_responses(FOUND, FOUND))
    reviewer = FakeAdapter(iter_responses(CLEAN_REVIEW, CLEAN_REVIEW))

    delivery.run(
        Developer(),
        resolver=sdk_resolver(resolver),
        lookup=sdk_lookup(lookup),
        reviewer=sdk_reviewer(reviewer),
    )

    assert delivery.github.pr.checks.await_args_list == [call(PULL, sha=sha) for sha in pushed]
    assert len(pushed) == 2
    assert len(lookup.sessions) == 2
    assert len(resolver.sessions) == 4
    assert "Source: ticket #1" not in resolver.sessions[2].job.input
    assert [session.job.name for session in reviewer.sessions] == ["reviewer", "reviewer 2"]
    assert "Earlier local resolution" not in reviewer.sessions[1].job.input
    head = delivery_origin(delivery)[pushed[-1]].peel(pygit2.Commit)
    assert head.parent_ids == [pygit2.Oid(hex=pushed[0]), moved[0]]
    assert origin_head(delivery) == pushed[1]


def test_base_moves_while_pushed_head_checks_run(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = conflicting_delivery
    delivery.config = delivery.config.model_copy(update={"ci_interval": 0})
    pushed = report_push(delivery, monkeypatch)
    reviewer = FakeAdapter(iter_responses(CLEAN_REVIEW, CLEAN_REVIEW))
    resolver = FakeAdapter(iter_responses("## Resolved", "## Resolved"))
    polled: list[str] = []

    def checks(number: int, *, sha: str) -> list[Check]:
        if not polled:
            assert delivery.pull.mergeable is True
            polled.append(sha)
            return [Check(name="CI", status="in_progress")]
        if polled == [sha]:
            advance_base(delivery)
        polled.append(sha)
        return [Check(name="CI", status="completed", conclusion="success")]

    delivery.github.pr.checks.side_effect = checks
    delivery.run(Developer(), resolver=sdk_resolver(resolver), reviewer=sdk_reviewer(reviewer))

    assert len(pushed) == len(resolver.sessions) == 2
    assert polled == [pushed[0], pushed[0], pushed[1]]
    delivery.github.pr.merge_at.assert_awaited_once_with(PULL, pushed[1])


def test_approval_keeps_settlements_from_first_pushed_resolution(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = conflicting_delivery
    origin = delivery_origin(delivery)
    head_ref = f"refs/heads/{delivery.pull.head}"
    ours = origin.references[head_ref].peel(pygit2.Commit).id
    ours = add_commit(origin, head_ref, [ours], "Add branch file", {"b.txt": b"branch\n"})
    delivery.pull = delivery.pull.model_copy(update={"sha": str(ours)})
    add_parent(delivery)
    developer = Developer()

    def after_push() -> None:
        if len(pushed) == 1:
            base_ref = f"refs/heads/{delivery.pull.base}"
            base = origin.references[base_ref].peel(pygit2.Commit).id
            add_commit(origin, base_ref, [base], "Add base file", {"b.txt": b"base\n"})
            delivery.pull = delivery.pull.model_copy(update={"mergeable": False})

    pushed = report_push(delivery, monkeypatch, after_push=after_push)
    delivery.github.pr.commit_message.side_effect = lambda sha: (
        origin[sha].peel(pygit2.Commit).message
    )

    paths = iter((None, "a.txt", None, "b.txt"))

    def resolve(job: Job, count: int, message: str) -> str:
        path = next(paths)
        if path is None:
            return DECISION
        (job.cwd / path).write_text("resolved\n")
        return f"## Resolved\n\n- {path}: Settled {path}."

    lookup = FakeAdapter(iter_responses(FOUND, FOUND))
    reviewer = FakeAdapter(iter_responses(CLEAN_REVIEW, CLEAN_REVIEW))
    delivery.run(
        developer,
        resolver=sdk_resolver(FakeAdapter(resolve)),
        lookup=sdk_lookup(lookup),
        reviewer=sdk_reviewer(reviewer),
    )

    assert len(lookup.sessions) == len(pushed) == 2
    head = origin[pushed[-1]].peel(pygit2.Commit)
    assert head.tree["a.txt"].peel(pygit2.Blob).data == b"resolved\n"
    record = SettlementRecord.parse(head.message)
    assert record is not None
    assert record.files == (("a.txt", "Settled a.txt."), ("b.txt", "Settled b.txt."))
    assert [decision.quote for decision in record.decisions] == ["Keep the base behavior."] * 2
    approval = next(question for question in developer.asked if question.text == APPROVAL)
    assert "\n".join(record.approval_lines()) in approval.body


def test_third_resolution_not_started(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = conflicting_delivery

    def after_push() -> None:
        advance_base(delivery)

    pushed = report_push(delivery, monkeypatch, after_push=after_push)
    resolver = FakeAdapter(iter_responses("## Resolved", "## Resolved"))
    reviewer = FakeAdapter(iter_responses(CLEAN_REVIEW, CLEAN_REVIEW))

    with pytest.raises(FlowError, match=rf"#{PULL}.*2 resolutions"):
        delivery.run(Developer(), resolver=sdk_resolver(resolver), reviewer=sdk_reviewer(reviewer))

    assert len(resolver.sessions) == len(reviewer.sessions) == len(pushed) == 2
    assert origin_head(delivery) == pushed[1]
    repo = pygit2.Repository(str(resolver.sessions[-1].job.cwd))
    assert str(repo.head.target) == pushed[1]
    assert repo.state() == pygit2.enums.RepositoryState.NONE
    delivery.github.pr.comment.assert_not_awaited()


def test_stale_head_after_push_stops(conflicting_delivery: Delivery) -> None:
    delivery = conflicting_delivery
    before = delivery.pull.sha
    resolver = FakeAdapter(iter_responses("## Resolved"))

    with pytest.raises(FlowError, match="GitHub still shows head") as error:
        delivery.run(Developer(), resolver=sdk_resolver(resolver))

    assert before[:7] in str(error.value)
    assert origin_head(delivery)[:7] in str(error.value)
    assert len(resolver.sessions) == 1
    delivery.github.pr.comment.assert_not_awaited()


def test_resumed_review_rejection_keeps_record_and_allows_lookup(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = conflicting_delivery
    add_parent(delivery)
    resolver = FakeAdapter(iter_responses(DECISION, "## Resolved"))
    lookup = FakeAdapter([FOUND])
    with monkeypatch.context() as patch:
        patch.setattr(Commits, "push", AsyncMock(side_effect=RepositoryError("push failed")))
        with pytest.raises(RepositoryError, match="push failed"):
            delivery.run(Developer(), resolver=sdk_resolver(resolver), lookup=sdk_lookup(lookup))

    pushed = report_push(delivery, monkeypatch)
    resolver = FakeAdapter(iter_responses(DECISION, "## Resolved"))
    lookup = FakeAdapter(["## Not found"])
    reviewer = FakeAdapter(iter_responses(BLOCKING_REVIEW, CLEAN_REVIEW))
    delivery.run(
        Developer(decision_answer="Keep the branch behavior"),
        resolver=sdk_resolver(resolver),
        reviewer=sdk_reviewer(reviewer),
        lookup=sdk_lookup(lookup),
    )

    assert len(lookup.sessions) == 1
    head = delivery_origin(delivery)[pushed[0]].peel(pygit2.Commit)
    record = SettlementRecord.parse(head.message)
    assert record is not None
    assert [decision.source for decision in record.decisions] == [
        AnswerSource.TICKET,
        AnswerSource.DEVELOPER,
    ]


def test_push_rejects_head_changed_during_review(conflicting_delivery: Delivery) -> None:
    delivery = conflicting_delivery
    before = delivery.pull.sha

    def change_head(job: Job, count: int, message: str) -> str:
        repo = pygit2.Repository(str(job.cwd))
        old = repo.head.peel(pygit2.Commit)
        add_commit(repo, repo.head.name, [old.id], "Unreviewed change", {})
        return CLEAN_REVIEW

    with pytest.raises(FlowError, match="worktree head changed"):
        delivery.run(
            Developer(),
            resolver=sdk_resolver(FakeAdapter(iter_responses("## Resolved"))),
            reviewer=sdk_reviewer(FakeAdapter(change_head)),
        )

    assert origin_head(delivery) == before
    delivery.github.pr.checks.assert_not_awaited()


def test_push_uses_reviewed_sha_when_branch_advances(
    conflicting_delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = conflicting_delivery
    push = Commits.push
    heads: list[str] = []

    async def advance_then_push(commits: Commits, branch: str, **kwargs: str) -> None:
        repo = pygit2.Repository(str(resolver.sessions[0].job.cwd))
        reviewed = repo.head.peel(pygit2.Commit).id
        extra = add_commit(repo, repo.head.name, [reviewed], "Unreviewed change", {})
        heads.extend([str(reviewed), str(extra)])
        await push(commits, branch, **kwargs)
        delivery.pull = delivery.pull.model_copy(
            update={"sha": origin_head(delivery), "mergeable": True}
        )

    monkeypatch.setattr(Commits, "push", advance_then_push)
    resolver = FakeAdapter(iter_responses("## Resolved"))
    with pytest.raises(FlowStopped, match="left open"):
        delivery.run(Developer(decline=APPROVAL), resolver=sdk_resolver(resolver))

    assert origin_head(delivery) == heads[0]
    repo = pygit2.Repository(str(resolver.sessions[0].job.cwd))
    assert str(repo.head.target) == heads[1]


@pytest.fixture
def approval_record() -> SettlementRecord:
    return SettlementRecord(
        files=(("a.txt", "Kept the base"), ("other.py", "Kept both")),
        decisions=(
            DecisionSettlement("Keep both?", AnswerSource.TICKET, "Yes", 1, "Keep both"),
            DecisionSettlement("Keep both?", AnswerSource.DEVELOPER, "No"),
        ),
        skipped=(7,),
    )


def approval_body(delivery: Delivery, *, message: str | None) -> str:
    delivery.github.pr.commit_message.return_value = message
    developer = Developer(decline=APPROVAL)
    with pytest.raises(FlowStopped, match="left open"):
        delivery.run(developer)
    return next(question.body for question in developer.asked if question.text == APPROVAL)


def test_approval_lists_conflicted_files(
    delivery: Delivery, approval_record: SettlementRecord
) -> None:
    body = approval_body(delivery, message=f"Merge develop\n\n{approval_record.render()}")

    assert "**Conflict resolution**" in body
    assert "- a\\.txt — Kept the base" in body
    assert "- other\\.py — Kept both" in body


def test_approval_lists_ticket_answers(
    delivery: Delivery, approval_record: SettlementRecord
) -> None:
    body = approval_body(delivery, message=approval_record.render())

    ticket = r"Keep both\? — Yes — ticket #1, quote: “Keep both”"
    developer = r"Keep both\? — No — answered by the developer"
    assert body.index(ticket) < body.index(developer)
    assert "Parent #7 could not be read" in body


def test_approval_reads_commit_not_run_state(
    delivery: Delivery, approval_record: SettlementRecord
) -> None:
    sha = "b" * 40
    delivery.github.pr.get.side_effect = None
    delivery.github.pr.get.return_value = delivery.pull.model_copy(update={"sha": sha})
    body = approval_body(delivery, message=approval_record.render())

    assert "\n".join(approval_record.approval_lines()) in body
    assert not (delivery.github.repository.root / ".worktrees").exists()
    delivery.github.pr.commit_message.assert_awaited_once_with(sha)


@pytest.mark.parametrize(
    "message",
    [
        "Ordinary commit on top of the merge",
        "Document the Settlement record format",
        "Document the format\n\n```text\n\nSettlement record\n\nUnknown block\n```",
    ],
)
def test_approval_without_record_is_unchanged(delivery: Delivery, message: str) -> None:
    baseline = approval_body(delivery, message=None)

    assert approval_body(delivery, message=message) == baseline
    assert "Conflict resolution" not in baseline


def test_unreadable_record_is_shown(delivery: Delivery) -> None:
    body = approval_body(delivery, message="Merge develop\n\nSettlement record\n\nUnknown block")

    assert "The merge commit has a settlement record that Fugue could not read." in body


def test_commit_message_failure_stops(delivery: Delivery) -> None:
    delivery.github.pr.commit_message.side_effect = GitHubError("GitHub refused the commit read")
    developer = Developer()

    with pytest.raises(GitHubError, match="refused the commit read"):
        delivery.run(developer)

    assert APPROVAL not in developer.questions
    delivery.github.pr.comment.assert_not_awaited()
