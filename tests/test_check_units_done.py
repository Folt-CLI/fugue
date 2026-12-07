import asyncio
from collections.abc import Sequence
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Literal
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from githubkit.exception import RequestError, RequestTimeout
from httpx import ReadTimeout

from fugue.core.flow import CheckUnitsDone, UnitsCheck
from fugue.core.github import Github
from fugue.core.github.issues import Issues
from fugue.core.reporting import SilentReporter
from fugue.errors import FlowError, GitHubError
from fugue.models import ProjectItem, Ticket

DONE = "S5: Done"


def ticket(
    number: int,
    *,
    state: Literal["open", "closed"] = "open",
    reason: str | None = None,
    repository: str = "Folt-CLI/fugue",
) -> Ticket:
    return Ticket(
        number=number,
        title=f"Ticket {number}",
        state=state,
        state_reason=reason,
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        url=f"https://github.com/{repository}/issues/{number}",
    )


def project_item(number: int, fields: dict[str, str]) -> ProjectItem:
    return ProjectItem(
        id=number, kind="issue", number=number, title=f"Ticket {number}", fields=fields
    )


@pytest.fixture
def github() -> MagicMock:
    github = MagicMock(spec=Github)
    github.slug = "Folt-CLI/fugue"
    github.config = SimpleNamespace(project=2)
    github.issue = MagicMock()
    github.issue.sub_issues = AsyncMock()
    github.project = MagicMock()
    github.project.item = AsyncMock()
    return github


def check(github: Github, *, field: str = "Status", done: str = DONE) -> UnitsCheck:
    return asyncio.run(
        CheckUnitsDone(github, SilentReporter()).perform(ticket(273), field=field, done=done)
    )


def set_units(github: MagicMock, units: Sequence[Ticket]) -> None:
    github.issue.sub_issues.return_value = units
    github.project.item.side_effect = [
        project_item(unit.number, {"Status": DONE}) for unit in units
    ]


@pytest.mark.parametrize("parent_status", ["S0: To Do", DONE])
def test_passes_whatever_the_m_status(github: MagicMock, parent_status: str) -> None:
    units = [ticket(301), ticket(302, state="closed", reason="completed")]
    github.issue.sub_issues.return_value = units
    items = {unit.number: project_item(unit.number, {"Status": DONE}) for unit in units}
    items[273] = project_item(273, {"Status": parent_status})
    github.project.item.side_effect = lambda number, *, columns: items[number]

    assert check(github) == UnitsCheck(counted=tuple(units), left_out=())
    assert github.project.mock_calls == [
        call.item(301, columns=("Status",)),
        call.item(302, columns=("Status",)),
    ]


def test_names_every_unit_not_done(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(301), ticket(302), ticket(303)]
    github.project.item.side_effect = [
        project_item(301, {"Status": "S4: In Implementation"}),
        project_item(302, {"Status": "S5: done"}),
        project_item(303, {"Status": DONE}),
    ]

    with pytest.raises(FlowError) as raised:
        check(github)

    assert str(raised.value) == (
        "#273 has units that are not S5: Done: #301 (S4: In Implementation), #302 (S5: done)"
    )
    assert github.project.item.await_count == 3


def test_closed_completed_needs_done(github: MagicMock) -> None:
    unit = ticket(301, state="closed", reason="completed")
    github.issue.sub_issues.return_value = [unit]
    github.project.item.side_effect = [
        project_item(301, {"Status": "S0: To Do"}),
        project_item(301, {"Status": DONE}),
    ]

    with pytest.raises(FlowError) as raised:
        check(github)

    assert str(raised.value) == "#273 has units that are not S5: Done: #301 (S0: To Do)"
    assert check(github).counted == (unit,)
    assert github.issue.sub_issues.await_args_list == [
        call(273, limit=None),
        call(273, limit=None),
    ]


def test_not_planned_is_left_out(github: MagicMock) -> None:
    counted = (ticket(301), ticket(302))
    left_out = (
        ticket(303, state="closed", reason="not_planned"),
        ticket(304, state="closed", reason="not_planned", repository="other/repo"),
    )
    set_units(github, counted)
    github.issue.sub_issues.return_value = [counted[0], left_out[0], counted[1], left_out[1]]

    assert check(github) == UnitsCheck(counted=counted, left_out=left_out)
    assert github.issue.mock_calls == [call.sub_issues(273, limit=None)]
    assert github.project.mock_calls == [
        call.item(301, columns=("Status",)),
        call.item(302, columns=("Status",)),
    ]


def test_open_unit_blocks_until_not_planned(github: MagicMock) -> None:
    unit = ticket(301)
    finished = ticket(302)
    github.issue.sub_issues.return_value = [unit, finished]
    github.project.item.side_effect = [
        project_item(301, {"Status": "S0: To Do"}),
        project_item(302, {"Status": DONE}),
        project_item(302, {"Status": DONE}),
    ]

    with pytest.raises(FlowError) as raised:
        check(github)

    assert str(raised.value) == "#273 has units that are not S5: Done: #301 (S0: To Do)"
    dropped = ticket(301, state="closed", reason="not_planned")
    github.issue.sub_issues.return_value = [dropped, finished]
    assert check(github) == UnitsCheck(counted=(finished,), left_out=(dropped,))


def test_unreadable_status_is_named(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(301), ticket(302)]
    github.project.item.side_effect = [
        GitHubError("access denied"),
        GitHubError("#302 is not on project 2"),
    ]

    with pytest.raises(FlowError) as raised:
        check(github)

    assert str(raised.value) == (
        "#273 has units that are not S5: Done: #301 (cannot be read: access denied), "
        "#302 (cannot be read: #302 is not on project 2)"
    )


def test_no_project(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(301)]
    github.config.project = None

    with pytest.raises(FlowError) as raised:
        check(github)

    assert str(raised.value) == (
        "No project is set, so the status of #273's units cannot be checked. "
        "Set one with --project, GITHUB_PROJECT, or `fugue config set github.project N`."
    )
    github.project.item.assert_not_awaited()


@pytest.mark.parametrize("units", [[], [ticket(301, state="closed", reason="not_planned")]])
def test_nothing_to_count(github: MagicMock, units: list[Ticket]) -> None:
    github.issue.sub_issues.return_value = units
    github.config.project = None

    with pytest.raises(FlowError) as raised:
        check(github)

    assert str(raised.value) == (
        "#273 has no units to count: an M is delivered only with at least one unit "
        "that is not closed as not planned"
    )
    github.project.item.assert_not_awaited()


def test_reads_every_unit(github: MagicMock) -> None:
    units = [ticket(number) for number in range(301, 402)]
    set_units(github, units)

    assert check(github).counted == tuple(units)
    github.issue.sub_issues.assert_awaited_once_with(273, limit=None)
    assert github.project.item.await_args_list == [
        call(unit.number, columns=("Status",)) for unit in units
    ]


def test_other_repository(github: MagicMock) -> None:
    local = ticket(302, repository="folt-cli/FUGUE")
    github.issue.sub_issues.return_value = [ticket(302, repository="other/repo"), local]
    github.project.item.return_value = project_item(302, {"Status": DONE})

    with pytest.raises(FlowError) as raised:
        check(github)

    assert str(raised.value) == (
        "#273 has units that are not S5: Done: other/repo#302 "
        "(cannot be read: it is in another repository)"
    )
    github.project.item.assert_awaited_once_with(302, columns=("Status",))


@pytest.mark.parametrize("reason", ["duplicate", None])
def test_other_close_reasons_are_counted(github: MagicMock, reason: str | None) -> None:
    unit = ticket(301, state="closed", reason=reason)
    github.issue.sub_issues.return_value = [unit]
    github.project.item.side_effect = [
        project_item(301, {"Status": "S0: To Do"}),
        project_item(301, {"Status": DONE}),
    ]

    with pytest.raises(FlowError) as raised:
        check(github)

    assert str(raised.value) == "#273 has units that are not S5: Done: #301 (S0: To Do)"
    assert check(github).counted == (unit,)


@pytest.mark.parametrize("reason", ["reopened", "not_planned"])
def test_reopened_unit_is_counted(github: MagicMock, reason: str) -> None:
    unit = ticket(301, reason=reason)
    set_units(github, [unit])

    assert check(github) == UnitsCheck(counted=(unit,), left_out=())
    github.project.item.assert_awaited_once_with(301, columns=("Status",))


def test_field_name_case(github: MagicMock) -> None:
    unit = ticket(301)
    set_units(github, [unit])

    assert check(github, field="sTaTuS").counted == (unit,)
    github.project.item.assert_awaited_once_with(301, columns=("sTaTuS",))


@pytest.mark.parametrize("fields", [{"Status": ""}, {}])
@pytest.mark.parametrize("done", [DONE, ""])
def test_empty_status(github: MagicMock, fields: dict[str, str], done: str) -> None:
    github.issue.sub_issues.return_value = [ticket(301)]
    github.project.item.return_value = project_item(301, fields)

    with pytest.raises(FlowError) as raised:
        check(github, done=done)

    assert str(raised.value) == f"#273 has units that are not {done}: #301 (no status)"


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (RequestError(ConnectionError("connection refused")), "connection refused"),
        (RequestTimeout(ReadTimeout("")), "RequestTimeout"),
    ],
)
def test_network_error(github: MagicMock, error: RequestError, reason: str) -> None:
    github.issue.sub_issues.return_value = [ticket(301), ticket(302)]
    github.project.item.side_effect = [error, project_item(302, {"Status": "S0: To Do"})]

    with pytest.raises(FlowError) as raised:
        check(github)

    assert str(raised.value) == (
        f"#273 has units that are not S5: Done: #301 (cannot be read: {reason}), #302 (S0: To Do)"
    )
    assert github.project.item.await_count == 2


def test_listing_failure(github: MagicMock) -> None:
    error = GitHubError("Could not list units")
    github.issue.sub_issues.side_effect = error

    with pytest.raises(GitHubError) as raised:
        check(github)

    assert raised.value is error
    github.project.item.assert_not_awaited()


def test_sub_issues_keep_close_reason(github: MagicMock) -> None:
    github.repository = SimpleNamespace(owner="Folt-CLI", name="fugue", slug=github.slug)
    github.guard.return_value = nullcontext()
    github.client = MagicMock()
    first_page = SimpleNamespace(
        parsed_data=[
            SimpleNamespace(
                **ticket(301, state="closed", reason="not_planned").model_dump(),
                user=None,
                html_url=ticket(301).url,
            )
        ],
        raw_response=SimpleNamespace(links={"next": {}}),
    )
    second_page = SimpleNamespace(
        parsed_data=[
            SimpleNamespace(
                **ticket(302, state="closed", reason="completed").model_dump(),
                user=None,
                html_url=ticket(302).url,
            )
        ],
        raw_response=SimpleNamespace(links={}),
    )
    github.client.rest.issues.async_list_sub_issues = AsyncMock(
        side_effect=[first_page, second_page]
    )

    units = asyncio.run(Issues(github).sub_issues(273, limit=None))

    assert [(unit.number, unit.state, unit.state_reason) for unit in units] == [
        (301, "closed", "not_planned"),
        (302, "closed", "completed"),
    ]
