"""Read the tickets an M says it builds on."""

import re

from fugue.core.flow.actions.action import Action
from fugue.core.flow.sections import Sections
from fugue.errors import FlowError, GitHubError
from fugue.models import Ticket


class GatherBuildsOn(Action):
    PARTS = ("Read the tickets it builds on",)

    SECTION = re.compile(r"^(?:\*\*Builds on\*\*|#{1,6}\s*Builds on)\s*$", re.IGNORECASE)
    """The line that opens the Builds on section: a bold label or a heading."""
    COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
    LIST_MARKER = r"(?:[-+*]|\d+[.)])\s+"
    INLINE = re.compile(rf"(?:{LIST_MARKER})?(?:Builds on|\*\*Builds on\*\*):?\s+", re.IGNORECASE)
    LIST_ENTRY = re.compile(LIST_MARKER)
    REFERENCES = re.compile(r"#\d+(?:(?:\s*,\s*(?:and\s+)?|\s+(?:and\s+)?)#\d+)*\.?", re.IGNORECASE)

    async def perform(self, ticket: Ticket) -> list[Ticket]:
        """The tickets named in the M's Builds on section, in the order they are named. A ticket
        that cannot be read stops the run and is named, because the logic would be written without
        what the M builds on."""
        numbers = [n for n in self.numbers(ticket.body) if n != ticket.number]
        found: list[Ticket] = []
        async with self.part(self.PARTS[0]) as part:
            part.detail = ", ".join(f"#{n}" for n in numbers) or "nothing"
            for number in numbers:
                try:
                    found.append(await self.github.issue.get(number))
                except GitHubError as error:
                    raise FlowError(
                        f"#{ticket.number} builds on #{number}, which cannot be read: {error}"
                    ) from error
        return found

    @classmethod
    def numbers(cls, body: str, *, declared_only: bool = False) -> list[int]:
        """The ticket numbers in the Builds on section of a body: from its label to the next
        label or heading. Delivery also reads standalone Builds on lines and ignores fences."""
        lines = cls.COMMENT.sub("", body).splitlines()
        if declared_only:
            lines = list(Sections.without_fences(lines))
        inside = False
        found: list[int] = []
        for line in lines:
            stripped = line.strip()
            if cls.SECTION.match(stripped):
                inside = True
                continue
            declaration = cls.INLINE.match(stripped) if declared_only else None
            if declared_only and declaration is None and inside:
                declaration = cls.LIST_ENTRY.match(stripped)
            if inside and (stripped.startswith("**") or stripped.startswith("#")):
                if not declared_only:
                    break
                inside = False
            if declared_only:
                if declaration is None:
                    continue
                references = stripped[declaration.end() :].partition(":")[0].rstrip()
                if not cls.REFERENCES.fullmatch(references):
                    continue
            elif inside:
                references = stripped
            else:
                continue
            found += [int(n) for n in re.findall(r"(?<![\w/])#(\d+)", references)]
        return list(dict.fromkeys(found))
