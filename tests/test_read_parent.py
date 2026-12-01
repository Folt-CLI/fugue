import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from fugue.core.flow.actions.read_parent import ReadParent
from fugue.core.github import Github
from fugue.core.reporting import Event, Message, SilentReporter
from fugue.errors import FlowError
from fugue.models import Ticket


class RecordingReporter(SilentReporter):
    def __init__(self) -> None:
        self.events: list[Event] = []

    async def report(self, event: Event) -> None:
        self.events.append(event)

    @property
    def messages(self) -> list[str]:
        return [event.text for event in self.events if isinstance(event, Message)]


def ticket(number: int, issue_type: str) -> Ticket:
    return Ticket(
        number=number,
        title=f"Ticket {number}",
        issue_type=issue_type,
        state="open",
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        url=f"https://github.com/Folt-CLI/fugue/issues/{number}",
    )


@pytest.fixture
def github() -> MagicMock:
    github = MagicMock(spec=Github)
    github.issue = MagicMock()
    github.issue.parent = AsyncMock(return_value=None)
    github.issue.get = AsyncMock(return_value=ticket(5, "Feature"))
    return github


@pytest.fixture
def reporter() -> RecordingReporter:
    return RecordingReporter()


@pytest.mark.parametrize("parent_type", ["Epic", "Question", "Incident"])
def test_epic_or_l_parent_is_own_delivery(
    parent_type: str, github: MagicMock, reporter: RecordingReporter
) -> None:
    github.issue.parent.return_value = ticket(1, parent_type)

    assert asyncio.run(ReadParent(github, reporter).perform(ticket(268, "Task"))) is None

    assert reporter.messages == [
        f"#268 is under {parent_type} #1, which only groups it: it is its own delivery"
    ]
    github.issue.parent.assert_awaited_once_with(268)
    github.issue.get.assert_not_awaited()


@pytest.mark.parametrize("parent_type", ["Epic", "Question", "Incident"])
@pytest.mark.parametrize("state", ["open", "closed"])
def test_epic_or_l_parent_skips_m_checks(
    parent_type: str, state: str, github: MagicMock, reporter: RecordingReporter
) -> None:
    github.issue.parent.return_value = ticket(1, parent_type).model_copy(
        update={"state": state, "body": "Builds on #5"}
    )

    assert asyncio.run(ReadParent(github, reporter).perform(ticket(268, "Task"))) is None

    github.issue.get.assert_not_awaited()


@pytest.mark.parametrize("parent_type", ["Feature", "Bug", "Maintenance"])
def test_feature_bug_maintenance_parent_is_delivery(
    parent_type: str, github: MagicMock, reporter: RecordingReporter
) -> None:
    parent = ticket(1, parent_type)
    github.issue.parent.return_value = parent

    assert asyncio.run(ReadParent(github, reporter).perform(ticket(268, "Task"))) is parent

    assert reporter.messages == [f"Part of #1 Ticket 1 ({parent_type})"]


@pytest.mark.parametrize("parent_type", ["Feature", "Bug", "Maintenance"])
def test_closed_m_parent_is_refused(
    parent_type: str, github: MagicMock, reporter: RecordingReporter
) -> None:
    github.issue.parent.return_value = ticket(1, parent_type).model_copy(update={"state": "closed"})

    with pytest.raises(FlowError, match="#1 is closed: reopen it to work on #268"):
        asyncio.run(ReadParent(github, reporter).perform(ticket(268, "Task")))


@pytest.mark.parametrize("earlier_state", ["open", "closed"])
def test_m_parent_checks_builds_on(
    earlier_state: str, github: MagicMock, reporter: RecordingReporter
) -> None:
    parent = ticket(1, "Feature").model_copy(update={"body": "Builds on #5"})
    github.issue.parent.return_value = parent
    github.issue.get.return_value = ticket(5, "Feature").model_copy(update={"state": earlier_state})

    if earlier_state == "open":
        with pytest.raises(FlowError, match="#1 builds on #5, which is not closed yet"):
            asyncio.run(ReadParent(github, reporter).perform(ticket(268, "Task")))
    else:
        assert asyncio.run(ReadParent(github, reporter).perform(ticket(268, "Task"))) is parent

    github.issue.get.assert_awaited_once_with(5)


@pytest.mark.parametrize("parent_type", ["Task", "Test", "Documentation", "Unknown"])
def test_task_parent_or_other_invalid_type_is_refused(
    parent_type: str, github: MagicMock, reporter: RecordingReporter
) -> None:
    github.issue.parent.return_value = ticket(1, parent_type)

    with pytest.raises(FlowError, match=f"#268's parent #1 is a {parent_type}"):
        asyncio.run(ReadParent(github, reporter).perform(ticket(268, "Task")))


def test_untyped_parent_is_refused(github: MagicMock, reporter: RecordingReporter) -> None:
    github.issue.parent.return_value = ticket(1, "")

    with pytest.raises(FlowError, match="#268's parent #1 is a ticket with no type"):
        asyncio.run(ReadParent(github, reporter).perform(ticket(268, "Task")))


def test_no_parent_is_own_delivery(github: MagicMock, reporter: RecordingReporter) -> None:
    assert asyncio.run(ReadParent(github, reporter).perform(ticket(268, "Task"))) is None

    assert reporter.messages == ["#268 has no parent: it is its own delivery"]
    github.issue.get.assert_not_awaited()
