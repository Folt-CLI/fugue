"""Refuse an M that already has units."""

from fugue.core.flow.actions.action import Action
from fugue.errors import FlowError
from fugue.models import Ticket


class CheckNoUnits(Action):
    PARTS = ("Read the sub-issues from GitHub",)

    async def perform(self, ticket: Ticket) -> None:
        """Stop when the M has any sub-issue: its logic is decided and its units follow it, so a
        second run would write logic they no longer match."""
        async with self.part(self.PARTS[0]) as part:
            units = await self.github.issue.sub_issues(ticket.number)
            part.detail = f"{len(units)} found"
        if units:
            names = ", ".join(f"#{unit.number}" for unit in units)
            count = f"{len(units)} unit" + ("" if len(units) == 1 else "s")
            raise FlowError(
                f"#{ticket.number} already has {count} ({names}): an M that has units is not "
                "run again"
            )
