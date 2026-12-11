from pathlib import Path

import pytest

from fugue.configfiles import ConfigFiles, Scope
from fugue.core.settings import Settings
from fugue.core.work.config import WorkConfig
from fugue.errors import ConfigError


@pytest.fixture(autouse=True)
def isolate_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("FUGUE_WORK_BATCH_SIZE", raising=False)
    (tmp_path / ".git").mkdir()


def test_batch_size_default(monkeypatch: pytest.MonkeyPatch) -> None:
    assert WorkConfig.load().batch_size == 4
    monkeypatch.setenv("FUGUE_WORK_BATCH_SIZE", "")
    assert WorkConfig.load().batch_size == 4


def test_batch_size_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FUGUE_WORK_BATCH_SIZE", "1")
    assert WorkConfig.load().batch_size == 1


@pytest.mark.parametrize("value", ["0", "-3", "1.5", "four"])
@pytest.mark.parametrize("source", ["environment", "file"])
def test_batch_size_refused(
    value: str, source: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    if source == "environment":
        monkeypatch.setenv("FUGUE_WORK_BATCH_SIZE", value)
    else:
        path = tmp_path / ".fugue" / "config.toml"
        path.parent.mkdir()
        literal = '"four"' if value == "four" else value
        path.write_text(f"[work]\nbatch_size = {literal}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="FUGUE_WORK_BATCH_SIZE"):
        WorkConfig.load()


def test_batch_size_set_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"not a valid value for work\.batch_size"):
        Settings(ConfigFiles(tmp_path)).set("work.batch_size", "0", Scope.LOCAL)
    assert not (tmp_path / ".fugue" / "config.toml").exists()
