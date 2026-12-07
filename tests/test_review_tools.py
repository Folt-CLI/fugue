import pytest

from fugue.core.agents.toolsets import InlineComment, PullTools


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
