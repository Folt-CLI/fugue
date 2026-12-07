import asyncio
import shlex
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from fugue.core.reporting import SilentReporter
from fugue.core.settings import Settings
from fugue.core.work.config import WorkConfig
from fugue.core.work.unit.custom_steps import CustomCommandStep
from fugue.core.work.unit.nodes import CustomCommandNode, Finish, FixNode
from fugue.core.work.unit.state import UnitState
from fugue.core.work.unit.step_list import UnitStepList
from fugue.core.work.unit.verification import Verification
from fugue.errors import ConfigError, FlowError


@pytest.fixture(autouse=True)
def isolate_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("FUGUE_WORK_COMMAND_TIMEOUT", raising=False)


@pytest.mark.parametrize(
    ("argv", "feedback"),
    [
        ([sys.executable, "-c", "raise SystemExit('failed')"], "(exit 1)\n\nfailed\n"),
        (["./missing"], "(did not run)\n\ncommand not found"),
        ([sys.executable, "-c", "pass"], ""),
    ],
    ids=["nonzero", "missing", "success"],
)
def test_command_fails(tmp_path: Path, argv: list[str], feedback: str) -> None:
    step = CustomCommandStep(kind="command", name="Check", command=shlex.join(argv))
    node = CustomCommandNode(step)
    state = UnitState(number=1, pipeline=(step,), worktree=MagicMock(path=tmp_path))
    config = WorkConfig()
    deps = MagicMock(config=config, reporter=SilentReporter())

    detail = asyncio.run(node.act(state, deps))

    if feedback:
        assert detail == state.reason == "The custom command failed: Check"
        assert state.feedback == f"## Check\n`{step.command}` {feedback}"
        assert isinstance(node.after(state), FixNode)
    else:
        assert detail.endswith("s")
        assert state.reason == state.feedback == ""
        assert isinstance(node.after(state), Finish)
    assert config.command_timeout == 1800.0


def test_command_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FUGUE_WORK_GATE_TIMEOUT", "10")
    monkeypatch.setenv("FUGUE_WORK_COMMAND_TIMEOUT", "0.05")
    step = CustomCommandStep(
        kind="command",
        name="Slow check",
        command=shlex.join([sys.executable, "-c", "import time; time.sleep(0.5)"]),
    )
    node = CustomCommandNode(step)
    state = UnitState(number=1, pipeline=(step,), worktree=MagicMock(path=tmp_path))
    deps = MagicMock(config=WorkConfig(), reporter=SilentReporter())

    detail = asyncio.run(node.act(state, deps))

    assert detail == state.reason == "The custom command failed: Slow check"
    assert "(timed out)" in state.feedback
    assert isinstance(node.after(state), FixNode)


def test_gate_step_refused() -> None:
    before = UnitStepList.from_pipeline(("implement", "check_commits", "push"))
    proposal = UnitStepList.from_pipeline(("implement", "check_commits", "gate", "push"))

    with pytest.raises(FlowError, match=r"Unknown unit step 'gate'\."):
        before.check(proposal, started=0, has_plan=True)


def test_gate_setting_unknown() -> None:
    with pytest.raises(ConfigError, match=r"unknown setting 'work\.gate'"):
        Settings().get("work.gate")


def test_verification_before_push() -> None:
    schedule = UnitStepList.from_pipeline(("implement", "check_commits", "push"))

    updated = schedule.with_verification(2, Verification.COMMITS, push_enabled=True)

    assert updated.pipeline == ("implement", "check_commits", "check_commits", "push")


def test_verification_after_push() -> None:
    schedule = UnitStepList.from_pipeline(("implement", "check_commits", "push", "review"))

    updated = schedule.with_verification(3, Verification.COMMITS, push_enabled=True)

    assert updated.pipeline == (
        "implement",
        "check_commits",
        "push",
        "check_commits",
        "push",
        "review",
    )


def test_verification_push_removed() -> None:
    schedule = UnitStepList.from_pipeline(("implement", "check_commits", "done"))

    updated = schedule.with_verification(2, Verification.COMMITS, push_enabled=False)

    assert updated.pipeline == ("implement", "check_commits", "check_commits", "done")
