"""Check the tickets linked as blockers."""

import re

from fugue.core.flow.actions.action import Action
from fugue.errors import FlowError
from fugue.models import Ticket


class ReadBlockers(Action):
    PARTS = ("Read the blocking tickets from GitHub",)

    async def perform(self, number: int) -> None:
        async with self.part(self.PARTS[0]):
            blockers = await self.github.issue.blocked_by(number)
        open_blockers = [
            f"{self._reference(ticket)} {ticket.title}"
            for ticket in blockers
            if ticket.state == "open"
        ]
        if open_blockers:
            raise FlowError(f"#{number} is blocked by open tickets: {', '.join(open_blockers)}")

    def _reference(self, ticket: Ticket) -> str:
        """`#N` for a ticket of this repository, `owner/repo#N` for one of another, because a bare
        number would point to a different ticket there."""
        match = re.match(r"https://[^/]+/([^/]+/[^/]+)/", ticket.url)
        if match is None or match.group(1).casefold() == self.github.slug.casefold():
            return f"#{ticket.number}"
        return f"{match.group(1)}#{ticket.number}"
