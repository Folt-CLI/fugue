import asyncio
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from githubkit.exception import RequestError, RequestTimeout
from httpx2 import ReadTimeout

from fugue.core.flow import CheckClosable
from fugue.core.github import Github
from fugue.core.github.issue_fields import IssueField
from fugue.core.reporting import SilentReporter
from fugue.errors import FlowError, GitHubError
from fugue.models import ProjectField, ProjectItem, ProjectOption, Ticket

DONE = "S5: Done"


def ticket(number: int, *, repo: str = "Folt-CLI/fugue") -> Ticket:
    return Ticket(
        number=number,
        title=f"Ticket {number}",
        state="open",
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        url=f"https://github.com/{repo}/issues/{number}",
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


def project_item(number: int) -> ProjectItem:
    return ProjectItem(id=number, kind="issue", number=number, title=f"Ticket {number}")


@pytest.fixture
def github() -> Iterator[MagicMock]:
    github = MagicMock(spec=Github)
    github.config = SimpleNamespace(project=2)
    github.slug = "Folt-CLI/fugue"
    github.project = MagicMock()
    github.project.fields = AsyncMock(
        return_value=[
            project_field(1, "Disposition", "Developed", "Merged"),
            project_field(2, "Status", DONE),
        ]
    )
    github.project.item = AsyncMock(side_effect=lambda number, *, columns: project_item(number))
    github.project.set = AsyncMock()
    github.field = MagicMock()
    github.field.find = AsyncMock(return_value=None)
    github.field.set = AsyncMock()
    github.issue = MagicMock()
    github.issue.close = AsyncMock()

    yield github

    github.project.set.assert_not_awaited()
    github.field.set.assert_not_awaited()
    github.issue.close.assert_not_awaited()
    assert github.issue.mock_calls == []


def check(github: Github, tickets: Sequence[tuple[Ticket, str]]) -> object:
    action = CheckClosable(github, SilentReporter())
    return asyncio.run(
        action.perform(tickets, disposition_field="Disposition", status_field="Status", done=DONE)
    )


def test_passes_and_changes_nothing(github: MagicMock) -> None:
    github.project.fields.return_value = [
        project_field(1, "disposition", "developed", "Merged"),
        project_field(2, "status", "S5: done"),
    ]

    assert check(github, [(ticket(301), "Developed"), (ticket(273), "Merged")]) is None

    assert github.project.item.await_args_list == [call(301, columns=()), call(273, columns=())]


def test_missing_disposition_value(github: MagicMock) -> None:
    github.project.fields.return_value = [
        project_field(1, "Disposition", "Merged"),
        project_field(2, "Status", DONE),
    ]

    with pytest.raises(FlowError) as raised:
        check(github, [(ticket(301), "Developed")])

    assert (
        str(raised.value)
        == "Delivery cannot close its tickets: Disposition has no value 'Developed'"
    )


def test_no_project(github: MagicMock) -> None:
    github.config.project = None

    with pytest.raises(FlowError) as raised:
        check(github, [(ticket(301), "Developed")])

    assert str(raised.value) == (
        "No project is set, so delivery cannot close its tickets. "
        "Set one with --project, GITHUB_PROJECT, or `fugue config set github.project N`."
    )
    assert github.mock_calls == []


def test_not_on_project(github: MagicMock) -> None:
    github.project.item.side_effect = GitHubError("#301 is not on project 2")

    with pytest.raises(FlowError) as raised:
        check(github, [(ticket(301), "Developed")])

    assert str(raised.value) == "Delivery cannot close its tickets: #301 (#301 is not on project 2)"


def test_names_every_problem(github: MagicMock) -> None:
    github.project.fields.return_value = [
        project_field(1, "Disposition"),
        project_field(2, "Status"),
    ]
    github.project.item.side_effect = [
        GitHubError("#301 is not on project 2"),
        project_item(302),
        GitHubError("#273 is not on project 2"),
    ]

    with pytest.raises(FlowError) as raised:
        check(
            github,
            [(ticket(301), "Developed"), (ticket(302), "Developed"), (ticket(273), "Merged")],
        )

    assert str(raised.value) == (
        "Delivery cannot close its tickets: Disposition has no value 'Developed'; "
        "Disposition has no value 'Merged'; Status has no value 'S5: Done'; "
        "#301 (#301 is not on project 2); #273 (#273 is not on project 2)"
    )


def test_only_needed_values(github: MagicMock) -> None:
    github.project.fields.return_value = [
        project_field(1, "Disposition", "Merged"),
        project_field(2, "Status", DONE),
    ]

    assert check(github, [(ticket(301), "Merged")]) is None


@pytest.mark.parametrize("name", ["Disposition", "Status"])
def test_unsupported_project_field_type(github: MagicMock, name: str) -> None:
    github.project.fields.return_value = [
        field.model_copy(update={"type": "multi_select"}) if field.name == name else field
        for field in github.project.fields.return_value
    ]

    with pytest.raises(FlowError) as raised:
        check(github, [(ticket(301), "Merged")])

    assert str(raised.value) == (
        f"Delivery cannot close its tickets: {name} is a multi_select field and cannot be set here"
    )


def test_issue_field_option_case(github: MagicMock) -> None:
    github.field.find.side_effect = [
        IssueField(id=1, name="Disposition", data_type="single_select", options=("developed",)),
        None,
    ]

    with pytest.raises(FlowError) as raised:
        check(github, [(ticket(301), "Developed")])

    assert (
        str(raised.value)
        == "Delivery cannot close its tickets: Disposition has no value 'Developed'"
    )


@pytest.mark.parametrize("missing", [("Disposition",), ("Status",), ("Disposition", "Status")])
def test_missing_field(github: MagicMock, missing: tuple[str, ...]) -> None:
    github.project.fields.return_value = [
        field for field in github.project.fields.return_value if field.name not in missing
    ]

    with pytest.raises(FlowError) as raised:
        check(github, [(ticket(301), "Developed")])

    problems = "; ".join(f"the project has no field {name!r}" for name in missing)
    assert str(raised.value) == f"Delivery cannot close its tickets: {problems}"
    github.field.find.assert_not_awaited()
    github.project.item.assert_not_awaited()


def test_other_repository(github: MagicMock) -> None:
    with pytest.raises(FlowError) as raised:
        check(github, [(ticket(302, repo="other/repo"), "Developed"), (ticket(301), "Developed")])

    assert str(raised.value) == (
        "Delivery cannot close its tickets: other/repo#302 (it is in another repository)"
    )
    github.project.item.assert_awaited_once_with(301, columns=())


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (RequestError(ConnectionError("connection refused")), "connection refused"),
        (RequestTimeout(ReadTimeout("")), "RequestTimeout"),
    ],
)
def test_network_error(github: MagicMock, error: Exception, reason: str) -> None:
    github.project.item.side_effect = [error, project_item(302)]

    with pytest.raises(FlowError) as raised:
        check(github, [(ticket(301), "Developed"), (ticket(302), "Developed")])

    assert str(raised.value) == f"Delivery cannot close its tickets: #301 ({reason})"
    assert github.project.item.await_args_list == [call(301, columns=()), call(302, columns=())]
