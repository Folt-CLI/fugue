import asyncio
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from githubkit.exception import RequestError
from test_check_units_done import project_item, ticket

from fugue.core.reporting import SilentReporter
from fugue.core.work.batch import Batch, BlockedUnit, PickBatch
from fugue.core.work.config import WorkConfig
from fugue.core.work.size import Size
from fugue.errors import FlowError, GitHubError

pytest_plugins = ("test_check_units_done",)

CONFIG = WorkConfig()


@pytest.fixture(autouse=True)
def project(github: MagicMock) -> None:
    github.issue.blocked_by = AsyncMock(return_value=[])
    github.project.item.side_effect = lambda number, *, columns: project_item(
        number, {"Status": CONFIG.todo_status}
    )


def pick(github: MagicMock, batch_size: int = 4) -> Batch:
    return asyncio.run(
        PickBatch(github, SilentReporter()).perform(
            ticket(402),
            field=CONFIG.status_field,
            done=CONFIG.done_status,
            continuing=(CONFIG.started_status, CONFIG.review_status),
            batch_size=batch_size,
        )
    )


def set_statuses(github: MagicMock, statuses: dict[int, str]) -> None:
    github.project.item.side_effect = lambda number, *, columns: project_item(
        number, {"status": statuses[number], "Size": "xs" if number == 1 else "S"}
    )


def test_cap_then_next_batch(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(n) for n in range(7, 0, -1)]
    github.issue.blocked_by.side_effect = lambda n: [ticket(2)] if n == 7 else []
    statuses = dict.fromkeys(range(1, 8), CONFIG.todo_status)
    set_statuses(github, statuses)

    batch = pick(github)
    assert [unit.ticket.number for unit in batch.units] == [1, 2, 3, 4]
    assert batch.units[0].size is Size.XS
    assert batch.blocked == ()
    github.issue.sub_issues.assert_awaited_once_with(402, limit=None)
    assert github.project.item.await_args_list == [
        call(n, columns=("Status", "Size")) for n in range(1, 8)
    ]

    statuses.update(dict.fromkeys(range(1, 5), CONFIG.done_status))
    github.issue.blocked_by.reset_mock()
    assert [unit.ticket.number for unit in pick(github).units] == [5, 6, 7]
    assert github.issue.blocked_by.await_args_list == [call(5), call(6), call(7)]


@pytest.mark.parametrize("also_closed", [False, True])
def test_done_blocker_passes(github: MagicMock, also_closed: bool) -> None:
    github.issue.sub_issues.return_value = [ticket(1), ticket(2)]
    set_statuses(github, {1: CONFIG.todo_status, 2: CONFIG.done_status})
    blockers = [ticket(2)]
    if also_closed:
        blockers.append(ticket(8, state="closed"))
    github.issue.blocked_by.return_value = blockers
    assert [unit.ticket.number for unit in pick(github).units] == [1]


def test_outside_blocker_reported(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(1)]
    github.issue.blocked_by.return_value = [ticket(2)]
    assert pick(github).blocked == (BlockedUnit(ticket(1), ("#2 Ticket 2",)),)


def test_in_review_blocker_blocks(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(1), ticket(2)]
    set_statuses(github, {1: CONFIG.started_status, 2: CONFIG.review_status})
    github.issue.blocked_by.side_effect = lambda n: [ticket(2)] if n == 1 else []

    batch = pick(github)
    assert [unit.ticket.number for unit in batch.units] == [2, 1]
    assert batch.units[1].builds_on == (2,)
    assert batch.units[1].continued


def test_batch_size_one(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(2), ticket(1)]
    set_statuses(github, {1: CONFIG.started_status, 2: CONFIG.ready_status})
    assert [unit.ticket.number for unit in pick(github, batch_size=1).units] == [1]


def test_continued_marked(github: MagicMock) -> None:
    statuses = (
        CONFIG.todo_status,
        CONFIG.analysis_status,
        CONFIG.ready_status,
        CONFIG.started_status,
        CONFIG.review_status,
    )
    github.issue.sub_issues.return_value = [ticket(n) for n in range(1, 6)]
    set_statuses(github, dict(enumerate(statuses, 1)))
    batch = pick(github, batch_size=5)
    assert [unit.status for unit in batch.units] == list(statuses[3:] + statuses[:3])
    assert [unit.continued for unit in batch.units] == [True, True, False, False, False]


def test_continued_units_picked_before_cap(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(n) for n in range(1, 6)]
    statuses = dict.fromkeys(range(2, 6), CONFIG.started_status)
    set_statuses(github, {1: CONFIG.ready_status, **statuses})
    assert [unit.ticket.number for unit in pick(github).units] == [2, 3, 4, 5]


def test_all_done(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(1), ticket(2, state="closed")]
    set_statuses(github, {1: CONFIG.done_status})
    batch = pick(github)
    assert batch.finished
    assert batch.units == ()
    assert batch.blocked == ()
    assert batch.done == (ticket(1),)
    github.issue.blocked_by.assert_not_awaited()


def test_none_eligible(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(1), ticket(2)]
    github.issue.blocked_by.return_value = [ticket(3), ticket(4)]
    batch = pick(github)
    assert not batch.finished
    assert batch.units == ()
    assert batch.blocked == tuple(
        BlockedUnit(ticket(n), ("#3 Ticket 3", "#4 Ticket 4")) for n in (1, 2)
    )


def test_batch_is_fixed(github: MagicMock) -> None:
    units = [ticket(1), ticket(2)]
    github.issue.sub_issues.return_value = units
    batch = pick(github)
    units[0] = ticket(1, state="closed")
    units.append(ticket(3))
    assert [unit.ticket.number for unit in batch.units] == [1, 2]
    assert batch.units[0].size is None
    assert [unit.ticket.number for unit in pick(github).units] == [2, 3]


def test_other_repository_blocker(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(1), ticket(2)]
    set_statuses(github, {1: CONFIG.todo_status, 2: CONFIG.done_status})
    github.issue.blocked_by.return_value = [ticket(2, repository="other/repo")]
    assert pick(github).blocked == (BlockedUnit(ticket(1), ("other/repo#2 Ticket 2",)),)


@pytest.mark.parametrize(
    "error", [None, GitHubError("access denied"), RequestError(ConnectionError("refused"))]
)
def test_unreadable_status(github: MagicMock, error: Exception | None) -> None:
    github.issue.sub_issues.return_value = [ticket(1)]
    github.project.item.side_effect = error
    github.project.item.return_value = project_item(1, {"Status": ""})
    with pytest.raises(FlowError, match=r"#1"):
        pick(github)
    github.issue.blocked_by.assert_not_awaited()


def test_other_repository_unit(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(1, repository="other/repo")]
    with pytest.raises(FlowError, match=r"other/repo#1"):
        pick(github)
    github.project.item.assert_not_awaited()


def test_no_project(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(1)]
    github.config.project = None
    with pytest.raises(FlowError, match="No project is set"):
        pick(github)
    github.project.item.assert_not_awaited()


def test_chain_one_batch(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(n) for n in (3, 2, 1)]
    github.issue.blocked_by.side_effect = lambda n: [ticket(n - 1)] if n > 1 else []

    batch = pick(github)
    assert [unit.ticket.number for unit in batch.units] == [1, 2, 3]
    assert [unit.builds_on for unit in batch.units] == [(), (1,), (2,)]
    assert batch.blocked == ()


def test_chain_cut_by_cap(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(n) for n in (1, 2, 3)]
    github.issue.blocked_by.side_effect = lambda n: [ticket(n - 1)] if n > 1 else []

    batch = pick(github, batch_size=2)
    assert [unit.ticket.number for unit in batch.units] == [1, 2]
    assert batch.blocked == ()

    set_statuses(github, {1: CONFIG.done_status, 2: CONFIG.done_status, 3: CONFIG.todo_status})
    batch = pick(github, batch_size=2)
    assert [unit.ticket.number for unit in batch.units] == [3]
    assert batch.units[0].builds_on == ()


def test_outside_blocker_holds_chain(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(2), ticket(1)]
    blockers = {1: [ticket(9)], 2: [ticket(1)]}
    github.issue.blocked_by.side_effect = blockers.__getitem__

    batch = pick(github)
    assert batch.units == ()
    assert batch.blocked == (
        BlockedUnit(ticket(1), ("#9 Ticket 9",)),
        BlockedUnit(ticket(2), ("#1 Ticket 1",)),
    )

    blockers[1] = [ticket(9, state="closed")]
    assert [unit.ticket.number for unit in pick(github).units] == [1, 2]


def test_cycle_refused(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(n) for n in (1, 2, 3, 4)]
    blockers = {1: [ticket(2)], 2: [ticket(1)], 3: [ticket(1)], 4: []}
    github.issue.blocked_by.side_effect = blockers.__getitem__

    with pytest.raises(FlowError, match=r"cycle: #1, #2$"):
        pick(github, batch_size=1)


def test_order_after_blocker(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(1), ticket(3)]
    github.issue.blocked_by.side_effect = lambda n: [ticket(3)] if n == 1 else []
    set_statuses(github, {1: CONFIG.started_status, 3: CONFIG.todo_status})

    batch = pick(github)
    assert [unit.ticket.number for unit in batch.units] == [3, 1]
    assert batch.units[1].continued
    assert batch.units[1].builds_on == (3,)


def test_ready_units_ordered_by_ticket_number(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(n) for n in (1, 2, 3, 4)]
    blockers = {1: [ticket(3)], 2: [], 3: [], 4: []}
    github.issue.blocked_by.side_effect = blockers.__getitem__
    assert [unit.ticket.number for unit in pick(github).units] == [2, 3, 1, 4]


def test_closed_sub_issue_blocker_ignored(github: MagicMock) -> None:
    closed = ticket(2, state="closed")
    github.issue.sub_issues.return_value = [ticket(1), closed]
    github.issue.blocked_by.return_value = [closed]
    assert [unit.ticket.number for unit in pick(github).units] == [1]


def test_blockers_reported_in_github_order(github: MagicMock) -> None:
    github.issue.sub_issues.return_value = [ticket(n) for n in (1, 2, 3)]
    blockers = {1: [ticket(9)], 2: [], 3: [ticket(8), ticket(2), ticket(1), ticket(7)]}
    github.issue.blocked_by.side_effect = blockers.__getitem__

    batch = pick(github)
    assert batch.blocked[-1] == BlockedUnit(
        ticket(3), ("#8 Ticket 8", "#1 Ticket 1", "#7 Ticket 7")
    )
