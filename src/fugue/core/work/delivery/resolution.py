"""Read the resolver's final outcome."""

import re
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict

from fugue.core.flow.sections import Sections
from fugue.core.work.unit.decision import Decision

CONTEXT_STOP_CHOICE = "Stop and leave the conflict to the developer"


class Outcome(StrEnum):
    RESOLVED = "resolved"
    NEEDS_CONTEXT = "needs context"
    NEEDS_DECISION = "needs a decision"
    FAILED = "failed"


class Resolution(BaseModel):
    model_config = ConfigDict(frozen=True)

    outcome: Outcome
    tickets: tuple[int, ...] = ()
    decision: Decision | None = None
    notes: str = ""

    @classmethod
    def parse(cls, message: str) -> Self:
        headings = ("Resolved", "Needs context", Decision.HEADING)
        if sum(Sections.count(message, heading) for heading in headings) != 1:
            return cls(outcome=Outcome.FAILED)
        if (notes := Sections.get(message, "Resolved")) is not None:
            return cls(outcome=Outcome.RESOLVED, notes=notes)
        context = Sections.get(message, "Needs context")
        if context is not None:
            tickets = tuple(dict.fromkeys(map(int, re.findall(r"#(\d+)", context))))
            if tickets:
                return cls(outcome=Outcome.NEEDS_CONTEXT, tickets=tickets)
            return cls(outcome=Outcome.FAILED)
        return cls(outcome=Outcome.NEEDS_DECISION, decision=Decision.parse(message))

    def as_decision(self) -> Decision:
        tickets = ", ".join(f"#{number}" for number in self.tickets)
        question = (
            f"The resolver asked for the tickets {tickets} again after Fugue had read the tickets "
            "it first named. What should it do?"
        )
        choices = (
            "Resolve with the context it already has",
            CONTEXT_STOP_CHOICE,
        )
        body = f"{question}\n\n1. {choices[0]}\n2. {choices[1]}"
        return Decision.make(
            question=question,
            choices=choices,
            recommended=choices[0],
            reason="Fugue fetches ticket context once per resolution.",
            constraint=None,
            body=body,
        )
