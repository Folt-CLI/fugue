"""Read the Summary and numbered constraints of the tickets the resolver named."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from githubkit.exception import RequestError

from fugue.core.flow.actions.action import Action
from fugue.core.flow.sections import Sections
from fugue.errors import GitHubError


@dataclass(frozen=True)
class TicketContext:
    extracts: dict[int, str]
    unreadable: tuple[int, ...]


class ReadContext(Action):
    PARTS = ("Read the named tickets",)
    NUMBERED = re.compile(r"^\d+\.[ \t]+[^\n]+(?:\n(?:[ \t\r]*\n)*[ \t]+\S[^\n]*)*", re.MULTILINE)

    async def perform(self, numbers: Sequence[int]) -> TicketContext:
        extracts: dict[int, str] = {}
        unreadable: list[int] = []
        async with self.part(self.PARTS[0]):
            for number in dict.fromkeys(numbers):
                try:
                    ticket = await self.github.issue.get(number)
                except (GitHubError, RequestError):
                    unreadable.append(number)
                else:
                    extracts[number] = self._extract(ticket.body)
        return TicketContext(extracts, tuple(unreadable))

    @classmethod
    def _extract(cls, body: str) -> str:
        from fugue.core.work.unit.constraint_note import ConstraintNote

        summary = (Sections.get(body, "Summary") or "").strip()
        solution = Sections.get(body, "Solution", include_fences=False) or ""
        found = ConstraintNote.CONSTRAINTS.search(solution)
        constraints = "\n".join(cls.NUMBERED.findall(found.group(2))) if found else ""
        return "\n\n".join(part for part in (summary, constraints) if part)
