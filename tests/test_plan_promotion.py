import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from githubkit.exception import RequestError, RequestTimeout
from httpx import ConnectError as LegacyConnectError
from httpx2 import ConnectError, ReadTimeout, Request

from fugue.core.agents import AgentRunner, Prompts, Role, Template
from fugue.core.github import Github
from fugue.core.gitops import Worktree
from fugue.core.reporting import Event, Message, SilentReporter
from fugue.core.work.unit.sdk_agents import SdkUnitAgents
from fugue.core.work.unit.state import UnitState
from fugue.errors import FlowError, GitHubError
from fugue.models import Ticket

EVIDENCE = "A design decision is missing.\n\n- Define the expected behavior."
PROMOTION = f"PROMOTE M\n{EVIDENCE}"
COMMENT = f"#282 must be promoted to M.\n\n{EVIDENCE}"


class RecordingReporter(SilentReporter):
    def __init__(self) -> None:
        self.events: list[Event] = []

    async def report(self, event: Event) -> None:
        self.events.append(event)


@pytest.fixture
def github() -> MagicMock:
    github = MagicMock(spec=Github)
    github.issue = MagicMock(comment=AsyncMock())
    github.artifact = MagicMock(put=AsyncMock(return_value=SimpleNamespace(number=123)))
    return github


@pytest.fixture
def runner() -> MagicMock:
    return MagicMock(spec=AgentRunner, run=AsyncMock(return_value=PROMOTION))


@pytest.fixture
def agents(runner: MagicMock, github: MagicMock) -> SdkUnitAgents:
    prompts = MagicMock(spec=Prompts)
    prompts.artifact.return_value = Template(name="plan", text="# Plan")
    prompts.agent.return_value = Template(name=Role.PLAN, text="Plan the unit.")
    return SdkUnitAgents(runner, prompts, github)


@pytest.fixture
def state(tmp_path: Path) -> UnitState:
    return UnitState(
        number=282,
        ticket=Ticket(
            number=282,
            title="Plan promotion",
            state="open",
            updated_at=datetime(2026, 12, 1, tzinfo=UTC),
            url="https://github.com/Folt-CLI/fugue/issues/282",
        ),
        worktree=Worktree(
            path=tmp_path, branch="task/282", base="develop", new_branch=True, reused=False
        ),
    )


@pytest.mark.parametrize(
    ("answer", "body"),
    [
        (PROMOTION, COMMENT),
        (" \n  " + PROMOTION, COMMENT),
        ("PROMOTE M", "#282 must be promoted to M."),
        ("PROMOTE\n  A decision is missing.  ", "#282 must be promoted.\n\nA decision is missing."),
    ],
)
def test_posts_comment(
    answer: str,
    body: str,
    runner: MagicMock,
    github: MagicMock,
    agents: SdkUnitAgents,
    state: UnitState,
) -> None:
    runner.run.return_value = answer

    with pytest.raises(FlowError):
        asyncio.run(agents.plan(state, SilentReporter()))

    github.issue.comment.assert_awaited_once_with(282, body)


def test_promotion_stops(github: MagicMock, agents: SdkUnitAgents, state: UnitState) -> None:
    with pytest.raises(FlowError) as raised:
        asyncio.run(agents.plan(state, SilentReporter()))

    assert str(raised.value) == f"the plan agent says #282 must be promoted:\n{PROMOTION}"
    github.artifact.put.assert_not_awaited()


@pytest.mark.parametrize(
    "error",
    [
        GitHubError("permission denied"),
        RequestTimeout(
            ReadTimeout("request timed out", request=Request("POST", "https://api.github.com"))
        ),
        RequestError(ConnectError("connection refused")),
        RequestError(LegacyConnectError("connection refused")),
    ],
    ids=["github-error", "timeout", "connection-error", "legacy-connection-error"],
)
def test_post_fails(
    error: Exception, github: MagicMock, agents: SdkUnitAgents, state: UnitState
) -> None:
    github.issue.comment.side_effect = error
    reporter = RecordingReporter()

    with pytest.raises(FlowError) as raised:
        asyncio.run(agents.plan(state, reporter))

    assert str(raised.value) == f"the plan agent says #282 must be promoted:\n{PROMOTION}"
    assert reporter.events == [
        Message(text=f"Could not post the promotion note on #282: {error}", level="warning")
    ]


@pytest.mark.parametrize(
    "error", [RuntimeError("unexpected failure"), RequestError(RuntimeError("unexpected failure"))]
)
def test_post_fails_with_unexpected_error(
    error: Exception, github: MagicMock, agents: SdkUnitAgents, state: UnitState
) -> None:
    github.issue.comment.side_effect = error
    reporter = RecordingReporter()

    with pytest.raises(type(error), match="unexpected failure"):
        asyncio.run(agents.plan(state, reporter))

    assert reporter.events == []


def test_accepted_plan(
    runner: MagicMock, github: MagicMock, agents: SdkUnitAgents, state: UnitState
) -> None:
    answer = "# Plan\n\nImplement the unit."
    runner.run.return_value = answer

    assert asyncio.run(agents.plan(state, SilentReporter())) == "plan.md on #282 (artifact 123)"

    github.issue.comment.assert_not_called()
    github.artifact.put.assert_awaited_once_with(282, "plan.md", answer, type="plan")
    assert state.plan == answer


def test_promotion_twice(github: MagicMock, agents: SdkUnitAgents, state: UnitState) -> None:
    for _ in range(2):
        with pytest.raises(FlowError):
            asyncio.run(agents.plan(state, SilentReporter()))

    assert github.issue.comment.await_args_list == [call(282, COMMENT), call(282, COMMENT)]
