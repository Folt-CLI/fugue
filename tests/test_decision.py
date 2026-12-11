from fugue.core.work.unit.decision import Decision

WELL_FORMED = """Done what I could.

## Needs a decision

**Question:** Which storage should the cache use?

**Choices:**
1. Memory
2. Disk
3. Redis

**Recommended:** 2 - Disk survives a restart.

**Constraint:** C4
"""


def test_well_formed() -> None:
    decision = Decision.parse(WELL_FORMED)

    assert decision is not None
    assert decision.question == "Which storage should the cache use?"
    assert decision.choices == ("Memory", "Disk", "Redis")
    assert decision.recommended == "Disk"
    assert decision.reason == "Disk survives a restart."
    assert decision.constraint == 4
    assert not decision.malformed


def test_one_choice_is_malformed() -> None:
    message = (
        "## Needs a decision\n\n**Question:** Why?\n\n**Choices:**\n1. Only\n\n"
        "**Recommended:** 1 - x\n"
    )

    decision = Decision.parse(message)

    assert decision is not None
    assert decision.malformed
    assert decision.body == message.split("\n", 2)[2].strip("\n")


def test_no_question_is_malformed() -> None:
    message = "## Needs a decision\n\n**Choices:**\n1. A\n2. B\n\n**Recommended:** 1 - x\n"

    decision = Decision.parse(message)

    assert decision is not None
    assert decision.malformed


def test_recommendation_not_a_choice() -> None:
    message = WELL_FORMED.replace("2 - Disk survives", "5 - Disk survives")

    decision = Decision.parse(message)

    assert decision is not None
    assert decision.recommended is None
    assert decision.malformed


def test_no_constraint() -> None:
    none = Decision.parse(WELL_FORMED.replace("C4", "none"))
    missing = Decision.parse(WELL_FORMED.replace("**Constraint:** C4\n", ""))

    assert none is not None
    assert missing is not None
    assert none.constraint is None
    assert missing.constraint is None
    assert not none.malformed
    assert not missing.malformed


def test_no_block() -> None:
    assert Decision.parse("All done.\n\n## Summary\n\nNothing to ask.") is None


def test_heading_in_fence_ignored() -> None:
    assert Decision.parse("```\n## Needs a decision\n\n**Question:** x\n```\n") is None


def test_empty_block() -> None:
    decision = Decision.parse("## Needs a decision\n")

    assert decision is not None
    assert decision.malformed
    assert decision.question == ""
    assert decision.body == ""


def test_stops_at_next_heading() -> None:
    decision = Decision.parse(WELL_FORMED + "\n## Other\n\nlater text\n")

    assert decision is not None
    assert "later text" not in decision.body
    assert decision.constraint == 4
