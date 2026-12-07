import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Literal
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from githubkit.exception import RequestError, RequestTimeout
from httpx2 import ReadTimeout

from fugue.core.flow import CheckUnitDone
from fugue.core.github import Github
from fugue.core.reporting import SilentReporter
from fugue.errors import FlowError, GitHubError
from fugue.models import ProjectItem, Ticket

DONE = "S5: Done"
IN_IMPLEMENTATION = "S4: In Implementation"


def ticket(
    number: int,
    *,
    state: Literal["open", "closed"] = "open",
    reason: str | None = None,
) -> Ticket:
    return Ticket(
        number=number,
        title=f"Ticket {number}",
        state=state,
        state_reason=reason,
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        url=f"https://github.com/Folt-CLI/fugue/issues/{number}",
    )


def project_item(fields: dict[str, str]) -> ProjectItem:
    return ProjectItem(id=302, kind="issue", number=302, title="Ticket 302", fields=fields)


@pytest.fixture
def github() -> MagicMock:
    github = MagicMock(spec=Github)
    github.config = SimpleNamespace(project=2)
    github.issue = MagicMock()
    github.issue.sub_issues = AsyncMock()
    github.project = MagicMock()
    github.project.item = AsyncMock(return_value=project_item({"Status": DONE}))
    return github


def check(github: Github, unit: Ticket, *, field: str = "Status", done: str = DONE) -> object:
    action = CheckUnitDone(github, SilentReporter())
    return asyncio.run(action.perform(unit, field=field, done=done))


def test_done_passes(github: MagicMock) -> None:
    assert check(github, ticket(302)) is None


def test_not_done_names_status(github: MagicMock) -> None:
    github.project.item.return_value = project_item({"Status": IN_IMPLEMENTATION})

    with pytest.raises(FlowError) as raised:
        check(github, ticket(302))

    assert str(raised.value) == "#302 is not S5: Done (S4: In Implementation)"


@pytest.mark.parametrize("reason", ["completed", "not_planned"])
def test_closed_needs_done(github: MagicMock, reason: str) -> None:
    github.project.item.return_value = project_item({"Status": IN_IMPLEMENTATION})

    with pytest.raises(FlowError) as raised:
        check(github, ticket(302, state="closed", reason=reason))

    assert str(raised.value) == "#302 is not S5: Done (S4: In Implementation)"


def test_reads_only_the_unit(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(303)]

    check(github, ticket(302))

    assert github.issue.mock_calls == []
    assert github.project.mock_calls == [call.item(302, columns=("Status",))]


@pytest.mark.parametrize("reason", ["#302 is not on project 2", "access denied"])
def test_unreadable_status(github: MagicMock, reason: str) -> None:
    github.project.item.side_effect = GitHubError(reason)

    with pytest.raises(FlowError) as raised:
        check(github, ticket(302))

    assert str(raised.value) == f"#302 is not S5: Done (cannot be read: {reason})"


def test_no_project(github: MagicMock) -> None:
    github.config.project = None

    with pytest.raises(FlowError) as raised:
        check(github, ticket(302))

    assert str(raised.value) == (
        "No project is set, so the status of #302 cannot be checked. "
        "Set one with --project, GITHUB_PROJECT, or `fugue config set github.project N`."
    )
    github.project.item.assert_not_awaited()


@pytest.mark.parametrize("fields", [{"Status": ""}, {}])
@pytest.mark.parametrize("done", [DONE, ""])
def test_empty_status(github: MagicMock, fields: dict[str, str], done: str) -> None:
    github.project.item.return_value = project_item(fields)

    with pytest.raises(FlowError) as raised:
        check(github, ticket(302), done=done)

    assert str(raised.value) == f"#302 is not {done} (no status)"


def test_status_case(github: MagicMock) -> None:
    github.project.item.return_value = project_item({"Status": "S5: done"})

    with pytest.raises(FlowError) as raised:
        check(github, ticket(302))

    assert str(raised.value) == "#302 is not S5: Done (S5: done)"


def test_field_name_case(github: MagicMock) -> None:
    check(github, ticket(302), field="sTaTuS")

    github.project.item.assert_awaited_once_with(302, columns=("sTaTuS",))


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (RequestError(ConnectionError("connection refused")), "connection refused"),
        (RequestTimeout(ReadTimeout("")), "RequestTimeout"),
    ],
)
def test_network_error(github: MagicMock, error: Exception, reason: str) -> None:
    github.project.item.side_effect = error

    with pytest.raises(FlowError) as raised:
        check(github, ticket(302))

    assert str(raised.value) == f"#302 is not S5: Done (cannot be read: {reason})"
