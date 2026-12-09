from pathlib import Path
from unittest.mock import MagicMock

import pytest

from fugue.core.agents import toolsets
from fugue.core.agents.toolsets import InlineComment, PullTools
from fugue.core.work.unit.sdk_agents import SdkUnitAgents


@pytest.mark.parametrize(
    "marker",
    ["Blocking.", "Blocking:", "**Blocking**", "**Blocking**:", "**Blocking.**", "**Blocking:**"],
)
@pytest.mark.parametrize("uppercase", [False, True])
def test_marker_is_posted_once(marker: str, uppercase: bool) -> None:
    if uppercase:
        marker = marker.upper()
    comment = InlineComment(path="app.py", line=1, body=f" \t{marker} \n The call stalls.")

    (posted,) = PullTools._review_comments("request_changes", "Review findings", [comment])

    assert posted.body == "**Blocking**: The call stalls."


def test_word_in_a_sentence_is_kept() -> None:
    comment = InlineComment(path="app.py", line=1, body="Blocking call stalls the event loop")

    (posted,) = PullTools._review_comments("request_changes", "Review findings", [comment])

    assert posted.body == "**Blocking**: Blocking call stalls the event loop"


def test_named_unit_is_posted() -> None:
    comment = InlineComment(path="app.py", line=1, body="The call stalls.", unit=6)

    (posted,) = PullTools._review_comments(
        "request_changes", "Review findings", [comment], units=(5, 6)
    )

    assert posted.body == "**Blocking** (#6): The call stalls."


@pytest.mark.parametrize("unit", [None, 402])
def test_single_unit_fills_in(unit: int | None) -> None:
    comment = InlineComment(path="app.py", line=1, body="The call stalls.", unit=unit)

    (posted,) = PullTools._review_comments(
        "request_changes", "Review findings", [comment], units=(5,)
    )

    assert posted.body == "**Blocking** (#5): The call stalls."


@pytest.mark.parametrize("unit", [5, None])
def test_marker_with_unit_posted_once(unit: int | None) -> None:
    comment = InlineComment(path="app.py", line=1, body="**Blocking** (#5): x", unit=unit)

    (posted,) = PullTools._review_comments(
        "request_changes", "Review findings", [comment], units=(5, 6)
    )

    assert posted.body == "**Blocking** (#5): x"


def test_no_units_keeps_old_form() -> None:
    comment = InlineComment(path="app.py", line=1, body="x")

    (posted,) = PullTools._review_comments("request_changes", "Review findings", [comment])

    assert posted.body == "**Blocking**: x"


def test_server_passes_units(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    github = MagicMock()
    repository = MagicMock()
    server = MagicMock()
    pull_tools = MagicMock()
    monkeypatch.setattr(toolsets, "Github", github)
    monkeypatch.setattr(toolsets, "Repository", repository)
    monkeypatch.setattr(toolsets, "MCPServer", server)
    description = PullTools.server(tmp_path, 9, reviewer=True, units=(5,))
    monkeypatch.setattr(toolsets, "PullTools", pull_tools)

    assert description.args[-2:] == ("--unit", "5")
    toolsets.main(list(description.args[2:]))

    repository.discover.assert_called_once_with(tmp_path)
    pull_tools.assert_called_once_with(github.return_value, 9, reviewer=True, units=(5,))
    pull_tools.return_value.register.assert_called_once_with(server.return_value)
    server.return_value.run.assert_called_once_with()


def test_non_blocking_units() -> None:
    answer = (
        "## Blocking\n\nNone.\n\n## Non-blocking\n\n"
        "- **Nit** `a.py:1`: typo, see #402\n"
        "- **Gap** (#5) `a.py:2`: missed case\n"
        "- **Gap** (#7) `a.py:3`: missed case\n"
        "- (#7) `a.py:4`: typo\n"
        "- `a.py:5`: typo\n\n"
        "## Outside the change\n\n- `b.py:1`: typo\n"
    )

    assert SdkUnitAgents._non_blocking(answer, (5,)) == (
        "**Nit** (#5) `a.py:1`: typo, see #402",
        "**Gap** (#5) `a.py:2`: missed case",
        "**Gap** (#5) `a.py:3`: missed case",
        "(#5) `a.py:4`: typo",
        "(#5) `a.py:5`: typo",
    )
