import asyncio
from datetime import UTC, datetime
from typing import Literal
from unittest.mock import AsyncMock, MagicMock

import pytest

from fugue.core.flow import Checkpoint, FlowDeps, ReadBlockers
from fugue.core.github import Github
from fugue.core.reporting import SilentReporter
from fugue.core.work.config import WorkConfig
from fugue.core.work.unit.nodes import ReadTicketNode
from fugue.core.work.unit.state import UnitState
from fugue.errors import FlowError, GitHubError
from fugue.models import ProjectItem, Ticket


def ticket(number: int, state: Literal["open", "closed"] = "open") -> Ticket:
    return Ticket(
        number=number,
        title=f"Ticket {number}",
        issue_type="Task",
        state=state,
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        url=f"https://github.com/Folt-CLI/fugue/issues/{number}",
    )


@pytest.fixture
def github() -> MagicMock:
    github = MagicMock(spec=Github)
    github.slug = "Folt-CLI/fugue"
    github.issue = MagicMock()
    github.issue.blocked_by = AsyncMock(return_value=[])
    github.issue.parent = AsyncMock(return_value=None)
    return github


def test_open_blocker(github: MagicMock) -> None:
    github.issue.blocked_by.return_value = [ticket(12)]

    with pytest.raises(FlowError, match="#269 is blocked by open tickets: #12 Ticket 12"):
        asyncio.run(ReadBlockers(github, SilentReporter()).perform(269))

    github.issue.blocked_by.assert_awaited_once_with(269)


def test_only_closed(github: MagicMock) -> None:
    github.issue.blocked_by.return_value = [ticket(12, "closed")]

    assert asyncio.run(ReadBlockers(github, SilentReporter()).perform(269)) is None


def test_no_blockers(github: MagicMock) -> None:
    assert asyncio.run(ReadBlockers(github, SilentReporter()).perform(269)) is None


def test_mixed(github: MagicMock) -> None:
    github.issue.blocked_by.return_value = [ticket(12), ticket(13, "closed"), ticket(15)]

    with pytest.raises(FlowError) as error:
        asyncio.run(ReadBlockers(github, SilentReporter()).perform(269))

    assert "#12 Ticket 12" in str(error.value)
    assert "#15 Ticket 15" in str(error.value)
    assert "#13" not in str(error.value)


@pytest.mark.parametrize("on_project", [True, False])
def test_blocked_ticket_leaves_status(on_project: bool, github: MagicMock) -> None:
    github.issue.get = AsyncMock(return_value=ticket(269))
    github.issue.blocked_by.return_value = [ticket(12)]
    github.config = MagicMock(project=2)
    github.project = MagicMock()
    github.project.details = AsyncMock()
    github.project.set = AsyncMock()
    config = WorkConfig()
    if on_project:
        github.project.details.return_value = ProjectItem(
            id=1, kind="issue", title="Ticket 269", fields={"Status": config.todo_status}
        )
    else:
        github.project.details.side_effect = GitHubError("Ticket is missing from the project")
    reporter = MagicMock(spec=SilentReporter, wraps=SilentReporter())
    deps = FlowDeps(github, config, reporter, Checkpoint(reporter))

    with pytest.raises(FlowError, match="#12 Ticket 12"):
        asyncio.run(ReadTicketNode().act(UnitState(number=269), deps))

    github.project.set.assert_not_awaited()
    reporter.ask.assert_not_awaited()
