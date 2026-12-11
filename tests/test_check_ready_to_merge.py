import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest

from fugue.core.flow import CheckReadyToMerge, ReadyToMerge
from fugue.core.flow.actions import wait_for_checks
from fugue.core.github import Github
from fugue.core.reporting import SilentReporter
from fugue.errors import FlowError
from fugue.models import Check, PullRequest

HEAD = "0123456789abcdef"
MOVED_HEAD = "abcdef0123456789"
PASSED = Check(name="Tests", status="completed", conclusion="success")
FAILED = Check(name="Lint", status="completed", conclusion="failure")
RUNNING = Check(name="Build", status="in_progress")


@pytest.fixture
def pull() -> PullRequest:
    return PullRequest(
        number=273,
        title="Deliver ticket",
        state="open",
        head="feature/273-delivery",
        base="develop",
        sha=HEAD,
        mergeable=True,
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        url="https://github.com/Folt-CLI/fugue/pull/273",
    )


@pytest.fixture
def github(pull: PullRequest, monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    monkeypatch.setattr(CheckReadyToMerge, "MERGEABLE_PAUSE", 0)
    github = MagicMock(spec=Github)
    github.pr = MagicMock()
    github.pr.get = AsyncMock(return_value=pull)
    github.pr.checks = AsyncMock(return_value=[PASSED])
    github.branch = MagicMock()
    github.branch.default = AsyncMock(return_value="develop")
    return github


def check(
    github: Github,
    pull: PullRequest,
    *,
    base: str | None = "develop",
    timeout: float = 60,
    grace: float = 60,
) -> ReadyToMerge:
    action = CheckReadyToMerge(github, SilentReporter())
    return asyncio.run(action.perform(pull, base=base, timeout=timeout, interval=0, grace=grace))


def test_ready(github: MagicMock, pull: PullRequest) -> None:
    found = pull.model_copy(update={"mergeable": False, "draft": True, "base": "old-base"})
    result = check(github, found)

    assert result.sha == HEAD
    assert result.checks.waited
    assert not result.conflict
    assert result.checks.passed
    assert result.checks.checks == (PASSED,)
    github.pr.get.assert_awaited_once_with(pull.number)
    github.pr.checks.assert_awaited_once_with(pull.number, sha=HEAD)
    github.branch.default.assert_not_awaited()


@pytest.mark.parametrize(
    ("update", "reason"),
    [
        ({"draft": True}, r"#273.*draft"),
        ({"base": "main"}, r"#273.*main.*develop"),
    ],
)
def test_refuses_draft_or_other_base(
    github: MagicMock, pull: PullRequest, update: dict[str, object], reason: str
) -> None:
    github.pr.get.return_value = pull.model_copy(update=update)

    with pytest.raises(FlowError, match=reason):
        check(github, pull)

    github.pr.checks.assert_not_awaited()


def test_conflict(github: MagicMock, pull: PullRequest) -> None:
    github.pr.get.return_value = pull.model_copy(update={"mergeable": False})

    result = check(github, pull)

    assert result.sha == HEAD
    assert result.conflict
    assert not result.checks.waited

    github.pr.get.assert_awaited_once_with(pull.number)
    github.pr.checks.assert_not_awaited()


def test_unknown_mergeable(github: MagicMock, pull: PullRequest) -> None:
    github.pr.get.return_value = pull.model_copy(update={"mergeable": None})

    result = check(github, pull)

    assert result.sha == HEAD
    assert not result.conflict
    assert result.checks.passed
    assert github.pr.get.await_args_list == [call(pull.number)] * 4
    github.pr.checks.assert_awaited_once_with(pull.number, sha=HEAD)


def test_failed_check(github: MagicMock, pull: PullRequest) -> None:
    second_failure = Check(name="Types", status="completed", conclusion="failure")
    github.pr.checks.return_value = [FAILED, PASSED, second_failure]

    with pytest.raises(FlowError, match=r"#273.*Lint.*Types") as raised:
        check(github, pull)

    assert PASSED.name not in str(raised.value)


def test_timeout(github: MagicMock, pull: PullRequest) -> None:
    queued = Check(name="Package", status="queued")
    github.pr.checks.return_value = [RUNNING, PASSED, queued]

    with pytest.raises(FlowError, match=r"did not finish.*Build.*Package") as raised:
        check(github, pull, timeout=0)

    assert PASSED.name not in str(raised.value)


def test_no_checks(github: MagicMock, pull: PullRequest) -> None:
    github.pr.checks.return_value = []

    result = check(github, pull, grace=0)

    assert result.sha == HEAD
    assert not result.checks.waited
    assert result.checks.checks == ()


def test_reread_conflict(github: MagicMock, pull: PullRequest) -> None:
    github.pr.get.side_effect = [
        pull.model_copy(update={"mergeable": None}),
        pull.model_copy(update={"mergeable": False}),
    ]

    result = check(github, pull)

    assert result.sha == HEAD
    assert result.conflict
    assert not result.checks.waited

    assert github.pr.get.await_args_list == [call(pull.number)] * 2
    github.pr.checks.assert_not_awaited()


@pytest.mark.parametrize("state", ["merged", "closed"])
def test_no_longer_open(github: MagicMock, pull: PullRequest, state: str) -> None:
    github.pr.get.return_value = pull.model_copy(update={"state": state})

    with pytest.raises(FlowError, match=r"#273.*no longer open"):
        check(github, pull)

    github.pr.checks.assert_not_awaited()


def test_head_moves(github: MagicMock, pull: PullRequest) -> None:
    github.pr.get.side_effect = [
        pull.model_copy(update={"mergeable": None}),
        pull.model_copy(update={"sha": MOVED_HEAD}),
    ]
    github.pr.checks.side_effect = [[RUNNING], [PASSED]]

    result = check(github, pull)

    assert result.sha == MOVED_HEAD
    assert github.pr.get.await_args_list == [call(pull.number)] * 2
    assert github.pr.checks.await_args_list == [call(pull.number, sha=MOVED_HEAD)] * 2


@pytest.mark.parametrize("second_poll", [6.0, 15.0])
def test_early_deadline(
    github: MagicMock, pull: PullRequest, monkeypatch: pytest.MonkeyPatch, second_poll: float
) -> None:
    clock = SimpleNamespace(monotonic=MagicMock(side_effect=[0.0, 0.0, second_poll]))
    monkeypatch.setattr(wait_for_checks, "time", clock)
    github.pr.checks.return_value = []

    with pytest.raises(FlowError) as raised:
        check(github, pull, timeout=5, grace=10)

    assert str(raised.value) == f"the checks on {HEAD[:7]} did not finish in 5 seconds"
    assert github.pr.checks.await_args_list == [call(pull.number, sha=HEAD)] * 2


def test_default_branch(github: MagicMock, pull: PullRequest) -> None:
    github.branch.default.return_value = "main"
    github.pr.get.return_value = pull.model_copy(update={"base": "main"})

    assert check(github, pull, base=None).sha == HEAD
    github.branch.default.assert_awaited_once_with()


def test_failed_then_running(github: MagicMock, pull: PullRequest) -> None:
    github.pr.checks.side_effect = [[FAILED, RUNNING], [FAILED, PASSED]]

    with pytest.raises(FlowError, match=r"#273.*Lint"):
        check(github, pull)

    assert github.pr.checks.await_args_list == [call(pull.number, sha=HEAD)] * 2
