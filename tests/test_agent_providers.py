from pathlib import Path

import pytest

from fugue.config import AgentsConfig
from fugue.core.agents import AgentRunner
from fugue.core.agents.claude import ClaudeAdapter
from fugue.core.agents.codex import CodexAdapter
from fugue.core.agents.prompts import Role
from fugue.errors import ConfigError


def kits(runner: AgentRunner) -> list[str]:
    roles = (Role.LOGIC, Role.DELEGATOR, Role.PLAN, Role.IMPLEMENTATION, Role.REVIEWER)
    return [runner.adapter_for(role).name for role in roles]


def test_provider_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    names = ("DELEGATOR", "PLAN", "IMPLEMENTATION", "REVIEWER")
    for name in names:
        monkeypatch.delenv(f"FUGUE_AGENTS_{name}_PROVIDER", raising=False)
    adapters = {"claude": ClaudeAdapter(), "codex": CodexAdapter()}
    assert kits(AgentRunner.configured(adapters, AgentsConfig())) == [
        "claude",
        "claude",
        "claude",
        "codex",
        "codex",
    ]

    for name, kit in zip(names, ("codex", "codex", "claude", "claude"), strict=True):
        monkeypatch.setenv(f"FUGUE_AGENTS_{name}_PROVIDER", kit)
    assert kits(AgentRunner.configured(adapters, AgentsConfig())) == [
        "claude",
        "codex",
        "codex",
        "claude",
        "claude",
    ]

    monkeypatch.setenv("FUGUE_AGENTS_REVIEWER_PROVIDER", "other")
    with pytest.raises(ConfigError, match="FUGUE_AGENTS_REVIEWER_PROVIDER"):
        AgentsConfig.load()
