import pytest

from fugue.core.work.delivery.resolution import Outcome, Resolution

DECISION = """## Needs a decision

**Question:** Which behavior should the merge preserve?

**Choices:**
1. Keep the branch behavior
2. Keep the base behavior

**Recommended:** 1 - Preserve the ticket's behavior.

**Constraint:** C7
"""


def test_resolved() -> None:
    notes = "- a.txt: Kept the branch's behavior.\n\nChecks passed."
    result = Resolution.parse(f"## Resolved\n\n{notes}")
    assert result.outcome is Outcome.RESOLVED
    assert result.notes == notes


def test_needs_context() -> None:
    result = Resolution.parse("## Needs context\n\n- #12\n- #7\n- #12")

    assert result.outcome is Outcome.NEEDS_CONTEXT
    assert result.tickets == (12, 7)


def test_needs_decision() -> None:
    result = Resolution.parse(DECISION)

    assert result.outcome is Outcome.NEEDS_DECISION
    assert result.decision is not None
    assert result.decision.question == "Which behavior should the merge preserve?"
    assert result.decision.choices == ("Keep the branch behavior", "Keep the base behavior")
    assert result.decision.recommended == result.decision.choices[0]
    assert result.decision.constraint == 7


@pytest.mark.parametrize(
    "message", ["Plain text", "## Needs context", "## Needs context\n\nNo tickets"]
)
def test_no_outcome_failed(message: str) -> None:
    assert Resolution.parse(message).outcome is Outcome.FAILED


def test_two_outcomes_failed() -> None:
    assert (
        Resolution.parse(f"## Resolved\n\nChecks passed.\n\n{DECISION}").outcome is Outcome.FAILED
    )


def test_malformed_decision() -> None:
    result = Resolution.parse("## Needs a decision\n\nA developer must choose.")

    assert result.outcome is Outcome.NEEDS_DECISION
    assert result.decision is not None
    assert result.decision.malformed


def test_repeated_outcome_failed() -> None:
    assert Resolution.parse("## Resolved\n\n## Resolved").outcome is Outcome.FAILED


def test_as_decision() -> None:
    result = Resolution.parse("## Needs context\n\n- #12\n- #7").as_decision()

    assert not result.malformed
    assert result.question == (
        "The resolver asked for the tickets #12, #7 again after Fugue had read the tickets "
        "it first named. What should it do?"
    )
    assert result.choices == (
        "Resolve with the context it already has",
        "Stop and leave the conflict to the developer",
    )
    assert result.recommended == result.choices[0]
    assert result.constraint is None
    assert result.question in result.body
    assert all(choice in result.body for choice in result.choices)
