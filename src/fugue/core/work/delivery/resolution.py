"""Read the resolver's final outcome."""

import re
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict

from fugue.core.flow.sections import Sections
from fugue.core.work.unit.decision import Decision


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

    @classmethod
    def parse(cls, message: str) -> Self:
        headings = ("Resolved", "Needs context", Decision.HEADING)
        if sum(Sections.count(message, heading) for heading in headings) != 1:
            return cls(outcome=Outcome.FAILED)
        if Sections.get(message, "Resolved") is not None:
            return cls(outcome=Outcome.RESOLVED)
        context = Sections.get(message, "Needs context")
        if context is not None:
            tickets = tuple(dict.fromkeys(map(int, re.findall(r"#(\d+)", context))))
            if tickets:
                return cls(outcome=Outcome.NEEDS_CONTEXT, tickets=tickets)
            return cls(outcome=Outcome.FAILED)
        return cls(outcome=Outcome.NEEDS_DECISION, decision=Decision.parse(message))
