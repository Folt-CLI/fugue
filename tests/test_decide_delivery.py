import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, call

import pytest

from fugue.core.flow import DecideDelivery, DeliveryKind
from fugue.core.github import Github
from fugue.core.reporting import SilentReporter
from fugue.errors import FlowError, GitHubError
from fugue.models import Ticket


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
    return github


@pytest.mark.parametrize("issue_type", ["Feature", "Bug", "Maintenance"])
def test_m_type_skips_parent(issue_type: str, github: MagicMock) -> None:
    github.issue.parent.return_value = ticket(1, "Epic")

    kind = asyncio.run(DecideDelivery(github, SilentReporter()).perform(ticket(268, issue_type)))

    assert kind is DeliveryKind.M
    github.issue.parent.assert_not_awaited()


@pytest.mark.parametrize("issue_type", ["Task", "Test", "Documentation"])
def test_unit_with_no_parent_is_standalone(issue_type: str, github: MagicMock) -> None:
    kind = asyncio.run(DecideDelivery(github, SilentReporter()).perform(ticket(268, issue_type)))

    assert kind is DeliveryKind.STANDALONE_UNIT
    github.issue.parent.assert_awaited_once_with(268)


def test_no_parent_result_when_github_fails(github: MagicMock) -> None:
    error = GitHubError("Failed to read the parent")
    github.issue.parent.side_effect = error

    with pytest.raises(GitHubError) as raised:
        asyncio.run(DecideDelivery(github, SilentReporter()).perform(ticket(268, "Task")))

    assert raised.value is error


@pytest.mark.parametrize("parent_type", ["Epic", "Question", "Incident"])
def test_unit_with_grouping_parent_is_standalone(parent_type: str, github: MagicMock) -> None:
    github.issue.parent.return_value = ticket(1, parent_type)

    kind = asyncio.run(DecideDelivery(github, SilentReporter()).perform(ticket(268, "Test")))

    assert kind is DeliveryKind.STANDALONE_UNIT
    github.issue.parent.assert_awaited_once_with(268)


@pytest.mark.parametrize("parent_type", ["Feature", "Bug", "Maintenance"])
@pytest.mark.parametrize("state", ["open", "closed"])
def test_refuses_unit_of_m(parent_type: str, state: str, github: MagicMock) -> None:
    github.issue.parent.return_value = ticket(1, parent_type).model_copy(
        update={"state": state, "body": "Builds on #5"}
    )

    with pytest.raises(FlowError) as raised:
        asyncio.run(DecideDelivery(github, SilentReporter()).perform(ticket(268, "Task")))

    assert str(raised.value) == (
        f"#268 is a unit of {parent_type} #1: it is delivered with its M, so deliver #1"
    )
    assert github.issue.mock_calls == [call.parent(268)]


@pytest.mark.parametrize(
    ("issue_type", "reason"),
    [
        ("Epic", "is of type Epic"),
        ("Question", "is of type Question"),
        ("Incident", "is of type Incident"),
        ("Unknown", "is of type Unknown"),
        ("", "has no issue type"),
    ],
)
def test_refuses_other_type(issue_type: str, reason: str, github: MagicMock) -> None:
    with pytest.raises(FlowError) as raised:
        asyncio.run(DecideDelivery(github, SilentReporter()).perform(ticket(268, issue_type)))

    assert str(raised.value) == f"#268 {reason}: only an M or a standalone unit is delivered"
    assert github.issue.mock_calls == []


@pytest.mark.parametrize("parent_type", ["Task", "Test", "Documentation", "Unknown", ""])
def test_refuses_invalid_parent(parent_type: str, github: MagicMock) -> None:
    github.issue.parent.return_value = ticket(1, parent_type)

    with pytest.raises(FlowError) as raised:
        asyncio.run(DecideDelivery(github, SilentReporter()).perform(ticket(268, "Task")))

    assert str(raised.value) == (
        f"#268's parent #1 is a {parent_type or 'ticket with no type'}: "
        "a unit's parent must be a Feature, Bug, Maintenance, Epic, Question or Incident"
    )


def test_refusal_changes_nothing(github: MagicMock) -> None:
    github.issue.parent.return_value = ticket(1, "Feature")

    with pytest.raises(FlowError):
        asyncio.run(DecideDelivery(github, SilentReporter()).perform(ticket(268, "Task")))

    assert github.issue.mock_calls == [call.parent(268)]
