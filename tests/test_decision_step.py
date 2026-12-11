import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from fugue.core.flow import RunReporter
from fugue.core.github import Github
from fugue.core.reporting import (
    DECISION,
    Answer,
    Ask,
    Chat,
    Event,
    Message,
    Question,
    SilentReporter,
)
from fugue.core.work.unit.constraint_note import ConstraintNote
from fugue.core.work.unit.decision import Decision
from fugue.core.work.unit.decision_table import DecisionTable
from fugue.core.work.unit.nodes import (
    DecisionNode,
    FixNode,
    PendingDecisionsNode,
    StartImplementationNode,
    back_to_implementation,
)
from fugue.core.work.unit.state import UnitState
from fugue.errors import FlowError, FlowStopped, GitHubError
from fugue.models import Ticket

BODY = "## Summary\n\nx\n\n## Details\n\n_Pending._\n"
PIPELINE = ("start_implementation", "implement", "check_commits", "push")


def ticket(body: str) -> Ticket:
    return Ticket(
        number=5,
        title="Unit",
        body=body,
        state="open",
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        url="https://github.com/Folt-CLI/fugue/issues/5",
    )


class Talker(SilentReporter):
    """A reporter a person is behind: it answers from a script and keeps what it was shown."""

    def __init__(self, *answers: Answer, converse: bool = True) -> None:
        self.answers = list(answers)
        self.converse = converse
        self.events: list[Event] = []
        self.questions: list[Question] = []

    @property
    def can_converse(self) -> bool:
        return self.converse

    async def report(self, event: Event) -> None:
        self.events.append(event)

    async def ask(self, question: Question) -> Answer:
        self.questions.append(question)
        return self.answers.pop(0)

    @property
    def messages(self) -> list[Message]:
        return [event for event in self.events if isinstance(event, Message)]


class Store:
    def __init__(self, body: str = BODY) -> None:
        self.body = body
        self.github = MagicMock(spec=Github)
        self.github.issue = MagicMock()
        self.github.issue.get = AsyncMock(side_effect=lambda number: ticket(self.body))
        self.github.issue.edit = AsyncMock(side_effect=self.edit)

    async def edit(self, number: int, *, body: str) -> Ticket:
        self.body = body
        return ticket(body)


def decision(**changes: Any) -> Decision:
    fields: dict[str, Any] = {
        "question": "Which storage?",
        "choices": ("Memory", "Disk"),
        "recommended": "Disk",
        "reason": "It survives a restart.",
        "constraint": None,
        "body": "the block",
    }
    fields.update(changes)
    return Decision.make(**fields)


def state_with(raised: Decision | None, feedback: str = "") -> UnitState:
    return UnitState(
        number=5,
        pipeline=PIPELINE,
        implementation_position=1,
        next_position=3,
        decision=raised,
        feedback=feedback,
        status="S3",
    )


def run(store: Store, reporter: Talker, state: UnitState) -> Any:
    deps = MagicMock(github=store.github, reporter=reporter, run=None)
    ctx = MagicMock(state=state, deps=deps)
    return asyncio.run(DecisionNode().run(ctx))


def test_pick_recommendation() -> None:
    store, reporter = Store(), Talker(Answer(values=("Disk",)))
    state = state_with(decision())

    node = run(store, reporter, state)

    assert isinstance(node, StartImplementationNode)
    assert state.next_position == 0
    assert "| Answered (recommended) | Disk |" in store.body
    assert "Answer: Disk" in state.feedback
    assert state.decision is None
    assert not reporter.questions[0].text.endswith("Continue with fixing?")
    question = reporter.questions[0]
    assert isinstance(question, Ask)
    assert question.options == ("Memory", "Disk", "Stop")
    assert question.default == "Disk"
    assert question.other == "Write an answer"
    assert question.tags == (DECISION,)


def test_written_answer() -> None:
    store, reporter = Store(), Talker(Answer(values=("Disk",), other=True))
    state = state_with(decision())

    run(store, reporter, state)

    assert "| Answered (not recommended) | Disk |" in store.body


def test_no_person_stops_with_text() -> None:
    store, reporter = Store(), Talker(converse=False)
    state = state_with(decision())

    with pytest.raises(FlowStopped):
        run(store, reporter, state)

    assert reporter.questions == []
    text = reporter.messages[-1].text
    assert text.startswith("Decision for the developer")
    assert "Which storage?" in text
    assert "Answer it by running `fugue work 5` in a terminal." in text
    assert "| Pending |" in store.body


def test_stop_keeps_pending() -> None:
    store, reporter = Store(), Talker(Answer(values=("Stop",)))
    state = state_with(decision())
    store.github.issue.edit.reset_mock()

    with pytest.raises(FlowStopped):
        run(store, reporter, state)

    assert "| Pending |" in store.body
    assert state.status == "S3"
    assert state.decision is not None


def test_malformed_asks_chat() -> None:
    store, reporter = Store(), Talker(Answer(values=("Do this",)))
    state = state_with(decision(choices=("only",), body="the agent's block"))

    run(store, reporter, state)

    question = reporter.questions[0]
    assert isinstance(question, Chat)
    assert question.body == "the agent's block"
    assert question.tags == (DECISION,)
    assert "| Answered (not recommended) | Do this |" in store.body


def test_pending_write_fails() -> None:
    store, reporter = Store(), Talker(Answer(values=("Disk",)))
    store.github.issue.edit = AsyncMock(side_effect=GitHubError("denied"))
    state = state_with(decision())

    with pytest.raises(FlowError, match="not on #5"):
        run(store, reporter, state)

    assert reporter.questions == []
    assert "Which storage?" in reporter.messages[-1].text
    assert "fugue work 5" in reporter.messages[-1].text


def test_answer_write_fails() -> None:
    store, reporter = Store(), Talker(Answer(values=("Disk",)))
    state = state_with(decision())
    real = store.edit
    calls: list[int] = []

    async def edit(number: int, *, body: str) -> Ticket:
        calls.append(number)
        if len(calls) == 2:
            raise GitHubError("denied")
        return await real(number, body=body)

    store.github.issue.edit = AsyncMock(side_effect=edit)

    run(store, reporter, state)

    warnings = [m.text for m in reporter.messages if m.level == "warning"]
    assert len(warnings) == 1
    assert "not recorded on #5" in warnings[0]
    assert "Answer: Disk" in state.feedback


def test_constraint_note_added(monkeypatch: pytest.MonkeyPatch) -> None:
    add = AsyncMock(return_value=True)
    monkeypatch.setattr(ConstraintNote, "add", add)
    store, reporter = Store(), Talker(Answer(values=("Disk",)))
    parent = ticket("m")
    state = state_with(decision(constraint=4))
    state.parent = parent

    run(store, reporter, state)

    assert add.await_args is not None
    assert add.await_args.args[:4] == (5, parent, 4, "Disk")


def test_no_parent_with_constraint_warns() -> None:
    store, reporter = Store(), Talker(Answer(values=("Disk",)))
    state = state_with(decision(constraint=4))

    run(store, reporter, state)

    assert any("C4 is ignored" in m.text for m in reporter.messages)


def test_no_status_change() -> None:
    store, reporter = Store(), Talker(Answer(values=("Disk",)))
    state = state_with(decision())

    run(store, reporter, state)

    assert state.status == "S3"
    assert not [name for name in store.github.issue.method_calls if name[0] not in ("get", "edit")]


def test_repeat_is_asked_again() -> None:
    store, reporter = Store(), Talker(Answer(values=("Disk",)), Answer(values=("Disk",)))

    run(store, reporter, state_with(decision()))
    run(store, reporter, state_with(decision()))

    assert len(reporter.questions) == 2
    assert store.body.count("Answered (recommended)") == 2


def test_decision_tag_and_auto_mode(tmp_path: Path) -> None:
    inner = Talker(Answer(values=("Memory",)))
    wrapped = RunReporter(inner, run_id="r", flow="work", record=None, auto=True)
    store = Store()
    state = state_with(decision())
    deps = MagicMock(github=store.github, reporter=wrapped, run=None)

    asyncio.run(DecisionNode().act(state, deps))

    assert inner.questions[0].tags == (DECISION,)
    assert "Answer: Memory" in state.feedback


def test_any_terminal_reporter_can_answer() -> None:
    store, reporter = Store(), Talker(Answer(values=("Memory",)))

    run(store, reporter, state_with(decision()))

    assert "| Answered (not recommended) | Memory |" in store.body


def test_back_to_implementation_shared() -> None:
    state = state_with(None)
    deps = MagicMock(run=None)
    ctx = MagicMock(state=state, deps=deps)
    node = FixNode()
    node.execute = AsyncMock()  # type: ignore[method-assign]

    after = asyncio.run(node.run(ctx))

    assert type(after) is type(back_to_implementation(state)) is StartImplementationNode


def test_findings_kept_in_feedback() -> None:
    store, reporter = Store(), Talker(Answer(values=("Disk",)))
    state = state_with(decision(), feedback="- blocking finding")

    run(store, reporter, state)

    assert state.feedback.startswith("Decision: Which storage?\nAnswer: Disk")
    assert state.feedback.endswith("\n\n- blocking finding")


def test_pending_node_does_not_rewrite() -> None:
    store, reporter = Store(), Talker(Answer(values=("Disk",)))
    asyncio.run(DecisionTable(store.github).write_pending(5, decision()))
    state = state_with(None)
    deps = MagicMock(github=store.github, reporter=reporter, run=None)

    asyncio.run(PendingDecisionsNode().act(state, deps))

    rows = [line for line in store.body.split("\n") if line.startswith("| 1 |")]
    assert len(rows) == 1
    assert "Answered (recommended)" in rows[0]
