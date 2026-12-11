import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from fugue.core.flow.actions.record_answer import RecordAnswer
from fugue.core.flow.sections import Sections
from fugue.core.github import Github
from fugue.core.work.unit.decision import Decision
from fugue.core.work.unit.decision_table import DecisionTable
from fugue.errors import FlowError, GitHubError
from fugue.models import Ticket


def ticket(body: str) -> Ticket:
    return Ticket(
        number=5,
        title="Unit",
        body=body,
        state="open",
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        url="https://github.com/Folt-CLI/fugue/issues/5",
    )


class Store:
    """A fake ticket body that `issue.get` reads and `issue.edit` replaces."""

    def __init__(self, body: str) -> None:
        self.body = body
        self.github = MagicMock(spec=Github)
        self.github.issue = MagicMock()
        self.github.issue.get = AsyncMock(side_effect=lambda number: ticket(self.body))
        self.github.issue.edit = AsyncMock(side_effect=self.edit)

    async def edit(self, number: int, *, body: str) -> Ticket:
        self.body = body
        return ticket(body)


def decision(question: str = "Which storage?", **changes: object) -> Decision:
    fields: dict[str, object] = {
        "question": question,
        "choices": ("Memory", "Disk", "Redis"),
        "recommended": "Disk",
        "reason": "It survives a restart.",
        "constraint": 4,
        "body": "the block",
    }
    fields.update(changes)
    return Decision.make(**fields)  # type: ignore[arg-type]


BODY = "## Summary\n\nx\n\n## Details\n\n_Pending._\n"


def test_first_decision_creates_table() -> None:
    store = Store(BODY)

    recorded = asyncio.run(DecisionTable(store.github).write_pending(5, decision()))

    assert recorded.row == 1
    details = Sections.get(store.body, "Details")
    assert details is not None
    lines = details.splitlines()
    assert lines[0] == DecisionTable.LABEL
    assert lines[2:4] == [DecisionTable.HEADER, DecisionTable.RULE]
    assert len(lines) == 5
    assert "| Pending |" in lines[4]
    assert "C4" in lines[4]


def test_answer_recommended() -> None:
    store = Store(BODY)
    table = DecisionTable(store.github)
    recorded = asyncio.run(table.write_pending(5, decision()))

    asyncio.run(table.answer(5, recorded, "Disk", recommended=True))

    row = next(line for line in store.body.splitlines() if line.startswith("| 1 |"))
    assert "| Answered (recommended) | Disk |" in row
    assert asyncio.run(table.pending(5)) == []


def test_answer_not_recommended() -> None:
    store = Store(BODY)
    table = DecisionTable(store.github)
    recorded = asyncio.run(table.write_pending(5, decision()))

    asyncio.run(table.answer(5, recorded, "Something | else", recommended=False))

    assert "| Answered (not recommended) | Something \\| else |" in store.body


def test_pending_in_order() -> None:
    store = Store(BODY)
    table = DecisionTable(store.github)
    first = asyncio.run(table.write_pending(5, decision("First?")))
    asyncio.run(table.write_pending(5, decision("Second?")))
    asyncio.run(table.write_pending(5, decision("Third?")))
    asyncio.run(table.answer(5, first, "Disk", recommended=True))

    pending = asyncio.run(table.pending(5))

    assert [item.decision.question for item in pending] == ["Second?", "Third?"]
    assert [item.row for item in pending] == [2, 3]
    assert pending[0].decision.recommended == "Disk"
    assert pending[0].decision.reason == "It survives a restart."
    assert pending[0].decision.constraint == 4


def test_write_failure_reaches_caller() -> None:
    store = Store(BODY)
    store.github.issue.edit = AsyncMock(side_effect=GitHubError("denied"))

    with pytest.raises(GitHubError):
        asyncio.run(DecisionTable(store.github).write_pending(5, decision()))


def test_answer_failure_reaches_caller() -> None:
    store = Store(BODY)
    table = DecisionTable(store.github)
    recorded = asyncio.run(table.write_pending(5, decision()))
    store.github.issue.edit = AsyncMock(side_effect=GitHubError("denied"))

    with pytest.raises(GitHubError):
        asyncio.run(table.answer(5, recorded, "Disk", recommended=True))


def test_round_trip_special_characters() -> None:
    store = Store(BODY)
    table = DecisionTable(store.github)
    block = "## Needs a decision\n\n**Question:** a | b \\ c <br> d\n- x\n"
    sent = Decision.make(
        "Use a|b and C:\\dir?\nSecond line <br> end",
        ("a | b", "c\\", "x\ny <br> z"),
        "c\\",
        "because | \\ <br>\nnewline",
        None,
        block,
    )
    malformed = Decision.make("Q|", ("only",), None, "", None, block)
    asyncio.run(table.write_pending(5, sent))
    asyncio.run(table.write_pending(5, malformed))

    first, second = asyncio.run(table.pending(5))

    assert first.decision.question == sent.question
    assert first.decision.choices == sent.choices
    assert first.decision.recommended == sent.recommended
    assert first.decision.reason == sent.reason
    assert first.decision.constraint is None
    assert second.decision.malformed
    assert second.decision.body == block
    assert second.decision.question == "Q|"


def test_second_table_kept() -> None:
    details = RecordAnswer.add_row(BODY, "Why?", "Because")
    before = Sections.get(details, "Details")
    store = Store(details)
    table = DecisionTable(store.github)

    asyncio.run(table.write_pending(5, decision()))

    after = Sections.get(store.body, "Details")
    assert after is not None
    assert before is not None
    assert after.startswith(before)
    assert DecisionTable.HEADER in after
    again = RecordAnswer.add_row(store.body, "Next?", "Yes")
    assert "| Next? | Yes |" in again
    assert again.index("| Next? | Yes |") < again.index(DecisionTable.LABEL)


def test_other_details_text_kept() -> None:
    store = Store("## Details\n\nSome notes.\n")

    asyncio.run(DecisionTable(store.github).write_pending(5, decision()))

    details = Sections.get(store.body, "Details")
    assert details is not None
    assert details.startswith("Some notes.\n\n**Decisions**")


def test_missing_row() -> None:
    store = Store(BODY)
    table = DecisionTable(store.github)
    recorded = asyncio.run(table.write_pending(5, decision()))
    store.body = BODY

    with pytest.raises(FlowError):
        asyncio.run(table.answer(5, recorded, "Disk", recommended=True))
