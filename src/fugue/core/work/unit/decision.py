"""The decision an agent raises at the end of its job, read from its final message."""

import re
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict

from fugue.core.flow.sections import Sections


class Decision(BaseModel):
    """A question an agent cannot settle, with the choices it sees and the one it recommends.

        decision = Decision.parse(message)   # None when the message holds no decision

    The block the agent writes is a `## Needs a decision` section:

        **Question:** <one line>

        **Choices:**
        1. <choice>
        2. <choice>

        **Recommended:** <number of a choice> - <one sentence of reason>

        **Constraint:** C<number> or none

    A decision is `malformed` when it has no question, fewer than two choices or a
    recommendation that is not one of the choices. It is still a decision: it is asked with its
    `body`, the agent's whole block, and a written answer only."""

    model_config = ConfigDict(frozen=True)

    question: str
    choices: tuple[str, ...]
    recommended: str | None
    reason: str
    constraint: int | None
    body: str
    malformed: bool

    HEADING: ClassVar[str] = "Needs a decision"

    @classmethod
    def make(
        cls,
        question: str,
        choices: tuple[str, ...],
        recommended: str | None,
        reason: str,
        constraint: int | None,
        body: str,
    ) -> Self:
        """A decision, marked malformed when it breaks the rules above."""
        malformed = not question or len(choices) < 2 or recommended not in choices
        return cls(
            question=question,
            choices=choices,
            recommended=recommended,
            reason=reason,
            constraint=constraint,
            body=body,
            malformed=malformed,
        )

    @classmethod
    def parse(cls, message: str) -> Self | None:
        """The decision in the message, or None when it has no `## Needs a decision` block."""
        body = Sections.get(message, cls.HEADING)
        if body is None:
            return None
        question = cls._label(body, "Question")
        choices = tuple(
            re.sub(r"^\s*(?:\d+[.)]|[-*+])\s+", "", line).strip()
            for line in cls._label(body, "Choices", multiline=True).splitlines()
            if re.match(r"^\s*(?:\d+[.)]|[-*+])\s+\S", line)
        )
        recommended: str | None = None
        reason = ""
        text = cls._label(body, "Recommended")
        match = re.match(r"^\W*(\d+)\b\W*?(?:[-\u2013\u2014]\s*(.*))?$", text)
        if match is not None:
            index = int(match.group(1))
            if 1 <= index <= len(choices):
                recommended = choices[index - 1]
                reason = (match.group(2) or "").strip()
        constraint = None
        found = re.match(r"^C(\d+)\b", cls._label(body, "Constraint"), re.IGNORECASE)
        if found is not None:
            constraint = int(found.group(1))
        return cls.make(question, choices, recommended, reason, constraint, body)

    @staticmethod
    def _label(body: str, name: str, *, multiline: bool = False) -> str:
        """The text after `**name:**`: its line, or the lines up to the next label."""
        labels = r"\*\*[^*\n]+:\*\*"
        pattern = rf"^\s*\*\*{name}:\*\*[ \t]*(.*?)(?=^\s*{labels}|\Z)"
        found = re.search(pattern, body, re.IGNORECASE | re.MULTILINE | re.DOTALL)
        if found is None:
            return ""
        text = found.group(1).strip()
        return text if multiline else text.splitlines()[0].strip() if text else ""
