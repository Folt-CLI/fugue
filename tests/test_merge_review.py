import pytest
from test_resolution import DECISION

from fugue.core.work.delivery.review import MergeReview
from fugue.core.work.unit.decision import Decision
from fugue.errors import AgentError


@pytest.mark.parametrize(
    ("section", "findings"),
    [
        ("## Blocking\n\nNone.", ()),
        ("## Blocking\n\nnOnE", ()),
        ("## Blocking\n\n- First\n\nSecond", ("First", "Second")),
    ],
)
def test_review_parse(section: str, findings: tuple[str, ...]) -> None:
    assert MergeReview.parse(section).blocking == findings
    assert MergeReview.parse(f"{section}\n\n{DECISION}").decision == Decision.parse(DECISION)


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "### Blocking\n\n- The resolution drops validation.",
        "## Blocking\n\n",
        "## Blocking\n\nNone.\n\n## Blocking\n\n- The resolution drops validation.",
    ],
)
def test_review_rejects_unreadable_blocking_section(answer: str) -> None:
    with pytest.raises(AgentError, match="a single non-empty ## Blocking section"):
        MergeReview.parse(answer)
