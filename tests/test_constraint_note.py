import asyncio
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, MagicMock

from fugue.core.github import Github
from fugue.core.reporting import Event, Message, SilentReporter
from fugue.core.work.unit.constraint_note import ConstraintNote
from fugue.errors import GitHubError
from fugue.models import Ticket

DAY = date(2026, 12, 11)
ITEMS = "\n".join(f"{n}. Constraint {n} text" for n in range(1, 9))
BODY = (
    "## Summary\n\nx\n\n## Solution\n\n### Approach\n\nDo it.\n\n"
    f"### Constraints\n\n{ITEMS}\n\n### Flow\n\nnext\n\n## Details\n\n_Pending._\n"
)


def ticket(body: str) -> Ticket:
    return Ticket(
        number=1,
        title="M",
        body=body,
        state="open",
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        url="https://github.com/Folt-CLI/fugue/issues/1",
    )


class Recorder(SilentReporter):
    def __init__(self) -> None:
        self.events: list[Event] = []

    async def report(self, event: Event) -> None:
        self.events.append(event)

    @property
    def warnings(self) -> list[str]:
        return [e.text for e in self.events if isinstance(e, Message) and e.level == "warning"]


class Store:
    def __init__(self, body: str = BODY) -> None:
        self.body = body
        self.github = MagicMock(spec=Github)
        self.github.issue = MagicMock()
        self.github.issue.get = AsyncMock(side_effect=lambda number: ticket(self.body))
        self.github.issue.edit = AsyncMock(side_effect=self.edit)
        self.reporter = Recorder()
        self.note = ConstraintNote(self.github, self.reporter)

    async def edit(self, number: int, *, body: str) -> Ticket:
        self.body = body
        return ticket(body)

    def add(self, unit: int, constraint: int, answer: str) -> bool:
        return asyncio.run(self.note.add(unit, ticket(""), constraint, answer, DAY))


def test_adds_line_under_constraint() -> None:
    store = Store()

    assert store.add(7, 4, "Use disk")

    lines = store.body.splitlines()
    at = lines.index("4. Constraint 4 text")
    assert lines[at + 1] == "   - Changed on 2026-12-11 during #7: Use disk"
    assert lines[at + 2] == "5. Constraint 5 text"
    for n in range(1, 9):
        assert f"{n}. Constraint {n} text" in lines
    assert store.body.count("Changed on") == 1


def test_second_line_after_first() -> None:
    store = Store()

    store.add(7, 4, "first")
    store.add(8, 4, "second")

    lines = store.body.splitlines()
    at = lines.index("4. Constraint 4 text")
    assert lines[at + 1].endswith("during #7: first")
    assert lines[at + 2].endswith("during #8: second")
    assert lines[at + 3] == "5. Constraint 5 text"


def test_missing_constraint_warns() -> None:
    store = Store()

    assert not store.add(7, 12, "Use disk")

    assert store.body == BODY
    store.github.issue.edit.assert_not_called()
    assert "C12" in store.reporter.warnings[0]
    assert "Use disk" in store.reporter.warnings[0]


def test_failed_write_warns() -> None:
    store = Store()
    store.github.issue.edit = AsyncMock(side_effect=GitHubError("denied"))

    assert not store.add(7, 4, "Use disk")

    assert "C4" in store.reporter.warnings[0]
    assert "Use disk" in store.reporter.warnings[0]


def test_no_parent_warns() -> None:
    store = Store()

    wrote = asyncio.run(store.note.add(7, None, 4, "Use disk", DAY))

    assert not wrote
    store.github.issue.get.assert_not_called()
    store.github.issue.edit.assert_not_called()
    assert "C4 is ignored" in store.reporter.warnings[0]


def test_body_read_again_before_edit() -> None:
    store = Store()
    order: list[str] = []

    async def get(number: int) -> Ticket:
        order.append("get")
        return ticket(store.body)

    async def edit(number: int, *, body: str) -> Ticket:
        order.append("edit")
        return await store.edit(number, body=body)

    store.github.issue.get = AsyncMock(side_effect=get)
    store.github.issue.edit = AsyncMock(side_effect=edit)

    store.add(7, 4, "Use disk")

    assert order == ["get", "edit"]
    assert "Use disk" in store.body


def test_no_solution_section() -> None:
    store = Store("## Summary\n\nx\n")

    assert not store.add(7, 4, "Use disk")

    store.github.issue.edit.assert_not_called()
    assert "C4" in store.reporter.warnings[0]


def test_last_item_note_before_next_heading() -> None:
    store = Store()

    store.add(7, 8, "Use disk")

    lines = store.body.splitlines()
    at = lines.index("8. Constraint 8 text")
    assert lines[at + 1].startswith("   - Changed on")
    assert lines[at + 2 : at + 4] == ["", "### Flow"]


def test_answer_is_one_line() -> None:
    store = Store()

    store.add(7, 4, "first\nsecond   line")

    assert "during #7: first second line" in store.body
