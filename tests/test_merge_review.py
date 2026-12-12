import pytest
from test_resolution import DECISION

from fugue.core.work.delivery.review import MergeReview
from fugue.core.work.unit.decision import Decision


@pytest.mark.parametrize(
    ("section", "findings"),
    [
        ("## Blocking\n\nNone.", ()),
        ("## Blocking\n\nnOnE", ()),
        ("## Blocking\n\n- First\n\nSecond", ("First", "Second")),
        ("", ()),
    ],
)
def test_review_parse(section: str, findings: tuple[str, ...]) -> None:
    assert MergeReview.parse(section).blocking == findings
    assert MergeReview.parse(f"{section}\n\n{DECISION}").decision == Decision.parse(DECISION)
