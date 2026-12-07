import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from githubkit.exception import RequestError

from fugue.core.flow import CloseDelivered, DeliveryKind, UnitsCheck
from fugue.core.github import Github
from fugue.core.reporting import Message, Reporter
from fugue.errors import FlowError, GitHubError
from fugue.models import PullRequest, Ticket

DONE = "S5: Done"
NOW = datetime(2026, 12, 1, tzinfo=UTC)


def ticket(number: int) -> Ticket:
    return Ticket(
        number=number,
        title=f"Ticket {number}",
        state="open",
        updated_at=NOW,
        url=f"https://github.com/Folt-CLI/fugue/issues/{number}",
    )


@pytest.fixture
def pull() -> PullRequest:
    return PullRequest(
        number=25,
        title="Deliver ticket",
        state="merged",
        head="feature/10-delivery",
        base="develop",
        sha="0123456789abcdef",
        updated_at=NOW,
        url="https://github.com/Folt-CLI/fugue/pull/25",
    )


@pytest.fixture
def github() -> MagicMock:
    github = MagicMock(spec=Github)
    github.issue = MagicMock()
    tickets = {number: ticket(number) for number in (1, 2, 10, 11, 12)}
    github.issue.tickets = tickets
    github.issue.get = AsyncMock(side_effect=tickets.__getitem__)
    github.issue.sub_issues = AsyncMock(return_value=[ticket(11)])
    github.issue.parent = AsyncMock(return_value=ticket(2))
    github.project = MagicMock()
    github.project.fields_by_ticket = {number: {} for number in github.issue.tickets}
    github.branch = MagicMock()
    github.branch.default = AsyncMock(return_value="develop")
    github.writes = MagicMock()

    def close(number: int, *, not_planned: bool = False) -> Ticket:
        state_reason = "not_planned" if not_planned else "completed"
        closed = tickets[number].model_copy(
            update={"state": "closed", "state_reason": state_reason}
        )
        tickets[number] = closed
        return closed

    def item(number: int, *, columns: tuple[str, ...]) -> SimpleNamespace:
        fields = github.project.fields_by_ticket[number]
        wanted = {field.casefold() for field in columns}
        return SimpleNamespace(
            fields={key: value for key, value in fields.items() if key.casefold() in wanted}
        )

    def set_field(number: int, field: str, value: str) -> None:
        github.project.fields_by_ticket[number][field.casefold()] = value

    github.issue.close = AsyncMock(side_effect=close)
    github.project.item = AsyncMock(side_effect=item)
    github.project.set = AsyncMock(side_effect=set_field)
    github.writes.attach_mock(github.issue.close, "close")
    github.writes.attach_mock(github.project.set, "set")
    return github


def close_delivered(
    github: MagicMock,
    pull: PullRequest,
    *,
    kind: DeliveryKind = DeliveryKind.STANDALONE_UNIT,
    units: UnitsCheck | None = None,
    base: str | None = "develop",
    parent_disposition: str = "Merged",
    done: str = DONE,
    reporter: Reporter | None = None,
) -> list[int]:
    action = CloseDelivered(github, reporter if reporter is not None else MagicMock(spec=Reporter))
    return asyncio.run(
        action.perform(
            pull,
            ticket(10),
            kind=kind,
            units=units,
            base=base,
            disposition_field="Disposition",
            unit_disposition="Developed",
            parent_disposition=parent_disposition,
            status_field="Status",
            done=done,
        )
    )


def test_m_units_first(github: MagicMock, pull: PullRequest) -> None:
    units = UnitsCheck(counted=(ticket(11), ticket(12)), left_out=())
    reporter = MagicMock(spec=Reporter)
    assert close_delivered(github, pull, kind=DeliveryKind.M, units=units, reporter=reporter) == [
        11,
        12,
        10,
    ]
    assert github.writes.mock_calls == [
        call.set(11, "Disposition", "Developed"),
        call.set(11, "Status", DONE),
        call.close(11),
        call.set(12, "Disposition", "Developed"),
        call.set(12, "Status", DONE),
        call.close(12),
        call.set(10, "Disposition", "Merged"),
        call.set(10, "Status", DONE),
        call.close(10),
    ]
    assert all(github.issue.tickets[n].state_reason == "completed" for n in (11, 12, 10))
    assert reporter.report.await_args_list[-1] == call(Message(text="Closed #11, #12, #10"))


def test_not_planned_unit(github: MagicMock, pull: PullRequest) -> None:
    for number in (11, 12):
        github.issue.tickets[number] = ticket(number).model_copy(
            update={"state": "closed", "state_reason": "not_planned"}
        )
    units = UnitsCheck(counted=(ticket(11),), left_out=(github.issue.tickets[12],))

    assert close_delivered(github, pull, kind=DeliveryKind.M, units=units) == [10]
    assert github.issue.get.await_args_list == [call(11), call(10)]
    github.project.item.assert_awaited_once_with(10, columns=("Disposition", "Status"))
    assert github.writes.mock_calls == [
        call.set(10, "Disposition", "Merged"),
        call.set(10, "Status", DONE),
        call.close(10),
    ]


def test_closed_with_disposition(github: MagicMock, pull: PullRequest) -> None:
    github.issue.tickets[10] = ticket(10).model_copy(
        update={"state": "closed", "state_reason": "not_planned"}
    )
    github.issue.tickets[11] = ticket(11).model_copy(update={"state": "closed"})
    github.project.fields_by_ticket[10] = {"disposition": "Withdrawn"}
    github.project.fields_by_ticket[11] = {"disposition": "Superseded"}
    units = UnitsCheck(counted=(github.issue.tickets[11],), left_out=())

    assert close_delivered(github, pull, kind=DeliveryKind.M, units=units) == []
    assert github.project.item.await_args_list == [
        call(11, columns=("Disposition", "Status")),
        call(10, columns=("Disposition", "Status")),
    ]
    assert github.writes.mock_calls == []


def test_closed_without_disposition(github: MagicMock, pull: PullRequest) -> None:
    github.issue.tickets[11] = ticket(11).model_copy(update={"state": "closed"})
    github.project.fields_by_ticket[11] = {"disposition": ""}
    units = UnitsCheck(counted=(github.issue.tickets[11],), left_out=())

    assert close_delivered(github, pull, kind=DeliveryKind.M, units=units) == [11, 10]
    assert github.writes.mock_calls == [
        call.set(11, "Status", DONE),
        call.set(11, "Disposition", "Developed"),
        call.set(10, "Disposition", "Merged"),
        call.set(10, "Status", DONE),
        call.close(10),
    ]


def test_failure_then_rerun(github: MagicMock, pull: PullRequest) -> None:
    units = UnitsCheck(counted=(ticket(11), ticket(12)), left_out=())
    close: Callable[[int], Ticket] = github.issue.close.side_effect
    error = GitHubError("Cannot close the ticket")

    def fail_close(number: int) -> Ticket:
        if number == 12:
            raise error
        return close(number)

    github.issue.close.side_effect = fail_close

    with pytest.raises(FlowError) as raised:
        close_delivered(github, pull, kind=DeliveryKind.M, units=units)
    assert raised.value.__cause__ is error
    assert str(raised.value) == (
        "Closing stopped at #12: Cannot close the ticket. Closed: #11. Left: #12, #10"
    )
    assert github.issue.tickets[11].state == "closed"
    assert github.issue.tickets[12].state == "open"
    assert github.project.fields_by_ticket[12] == {"disposition": "Developed", "status": DONE}
    assert github.issue.get.await_args_list == [call(11), call(12)]

    github.issue.close.side_effect = close
    github.writes.reset_mock()

    assert close_delivered(github, pull, kind=DeliveryKind.M, units=units) == [12, 10]
    assert github.writes.mock_calls == [
        call.close(12),
        call.set(10, "Disposition", "Merged"),
        call.set(10, "Status", DONE),
        call.close(10),
    ]


@pytest.mark.parametrize("status_after_closing", [DONE, "S4: In Implementation"])
def test_second_run(github: MagicMock, pull: PullRequest, status_after_closing: str) -> None:
    units = UnitsCheck(counted=(ticket(11),), left_out=())
    assert close_delivered(github, pull, kind=DeliveryKind.M, units=units) == [11, 10]
    github.project.fields_by_ticket[11]["status"] = status_after_closing
    github.writes.reset_mock()
    reporter = MagicMock(spec=Reporter)

    assert close_delivered(github, pull, kind=DeliveryKind.M, units=units, reporter=reporter) == []
    assert github.writes.mock_calls == []
    assert [
        args.args[0]
        for args in reporter.report.await_args_list
        if isinstance(args.args[0], Message)
    ] == [Message(text="Nothing was left to close")]


def test_standalone(github: MagicMock, pull: PullRequest) -> None:
    assert close_delivered(github, pull, base=None) == [10]
    github.branch.default.assert_awaited_once_with()
    github.issue.sub_issues.assert_not_awaited()
    assert github.writes.mock_calls == [
        call.set(10, "Disposition", "Merged"),
        call.set(10, "Status", DONE),
        call.close(10),
    ]


def test_touches_only_delivered(github: MagicMock, pull: PullRequest) -> None:
    units = UnitsCheck(counted=(ticket(11),), left_out=(ticket(12),))
    assert close_delivered(github, pull, kind=DeliveryKind.M, units=units) == [11, 10]
    assert github.issue.get.await_args_list == [call(11), call(10)]
    assert github.project.item.await_args_list == [
        call(11, columns=("Disposition", "Status")),
        call(10, columns=("Disposition", "Status")),
    ]
    assert github.project.set.await_args_list == [
        call(11, "Disposition", "Developed"),
        call(11, "Status", DONE),
        call(10, "Disposition", "Merged"),
        call(10, "Status", DONE),
    ]
    assert github.issue.close.await_args_list == [call(11), call(10)]
    assert github.branch.mock_calls == []
    github.issue.parent.assert_not_awaited()
    github.issue.sub_issues.assert_not_awaited()


@pytest.mark.parametrize("update", [{"state": "open"}, {"base": "main"}])
def test_not_merged(github: MagicMock, pull: PullRequest, update: dict[str, str]) -> None:
    with pytest.raises(FlowError) as raised:
        close_delivered(github, pull.model_copy(update=update))
    assert str(raised.value) == (
        "Pull request #25 is not confirmed merged into develop, so no ticket was closed"
    )
    github.issue.get.assert_not_awaited()
    github.project.item.assert_not_awaited()
    assert github.writes.mock_calls == []


@pytest.mark.parametrize("kind", [DeliveryKind.M, DeliveryKind.STANDALONE_UNIT])
def test_closed_parent_without_disposition(
    github: MagicMock, pull: PullRequest, kind: DeliveryKind
) -> None:
    github.issue.tickets[10] = ticket(10).model_copy(update={"state": "closed"})
    units = UnitsCheck(counted=(), left_out=()) if kind is DeliveryKind.M else None

    assert close_delivered(github, pull, kind=kind, units=units) == [10]
    assert github.writes.mock_calls == [
        call.set(10, "Status", DONE),
        call.set(10, "Disposition", "Merged"),
    ]


@pytest.mark.parametrize(
    ("parent_disposition", "done"), [("Merged", DONE), ("merged", DONE), ("Merged", "s5: done")]
)
def test_only_close_missing(
    github: MagicMock, pull: PullRequest, parent_disposition: str, done: str
) -> None:
    github.project.fields_by_ticket[10] = {"disposition": "Merged", "status": DONE}

    assert close_delivered(github, pull, parent_disposition=parent_disposition, done=done) == [10]
    assert github.writes.mock_calls == [call.close(10)]


@pytest.mark.parametrize("kind", [DeliveryKind.M, DeliveryKind.STANDALONE_UNIT])
@pytest.mark.parametrize("failed_field", ["Status", "Disposition"])
def test_failure_then_rerun_on_closed_ticket(
    github: MagicMock, pull: PullRequest, kind: DeliveryKind, failed_field: str
) -> None:
    github.issue.tickets[10] = ticket(10).model_copy(
        update={"state": "closed", "state_reason": "completed"}
    )
    units = UnitsCheck(counted=(), left_out=()) if kind is DeliveryKind.M else None
    set_field: Callable[[int, str, str], None] = github.project.set.side_effect

    def fail_field(number: int, field: str, value: str) -> None:
        if field == failed_field:
            raise GitHubError(f"Cannot set {field}")
        set_field(number, field, value)

    github.project.set.side_effect = fail_field
    with pytest.raises(FlowError) as raised:
        close_delivered(github, pull, kind=kind, units=units)
    assert str(raised.value) == (
        f"Closing stopped at #10: Cannot set {failed_field}. Closed: none. Left: #10"
    )
    expected_fields = {"status": DONE} if failed_field == "Disposition" else {}
    assert github.project.fields_by_ticket[10] == expected_fields

    github.project.set.side_effect = set_field
    github.writes.reset_mock()

    assert close_delivered(github, pull, kind=kind, units=units) == [10]
    expected_writes = [] if failed_field == "Disposition" else [call.set(10, "Status", DONE)]
    assert github.writes.mock_calls == [*expected_writes, call.set(10, "Disposition", "Merged")]


def test_not_planned_standalone(github: MagicMock, pull: PullRequest) -> None:
    github.issue.tickets[10] = ticket(10).model_copy(
        update={"state": "closed", "state_reason": "not_planned"}
    )

    assert close_delivered(github, pull) == []
    github.project.item.assert_not_awaited()
    assert github.writes.mock_calls == []


def test_stale_snapshot(github: MagicMock, pull: PullRequest) -> None:
    github.issue.tickets[11] = ticket(11).model_copy(update={"state": "closed"})
    github.project.fields_by_ticket[11] = {"disposition": "Withdrawn", "status": DONE}
    units = UnitsCheck(counted=(ticket(11),), left_out=())

    assert close_delivered(github, pull, kind=DeliveryKind.M, units=units) == [10]
    assert github.writes.mock_calls == [
        call.set(10, "Disposition", "Merged"),
        call.set(10, "Status", DONE),
        call.close(10),
    ]


def test_read_failure(github: MagicMock, pull: PullRequest) -> None:
    error = RequestError(ConnectionError())
    github.project.item.side_effect = error
    units = UnitsCheck(counted=(ticket(11),), left_out=())

    with pytest.raises(FlowError) as raised:
        close_delivered(github, pull, kind=DeliveryKind.M, units=units)
    assert raised.value.__cause__ is error
    assert str(raised.value) == "Closing stopped at #11: RequestError. Closed: none. Left: #11, #10"
    github.issue.get.assert_awaited_once_with(11)
    assert github.writes.mock_calls == []
