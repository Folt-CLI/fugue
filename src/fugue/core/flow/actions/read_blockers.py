"""Check the tickets linked as blockers."""

from fugue.core.flow.actions.action import Action
from fugue.errors import FlowError


class ReadBlockers(Action):
    PARTS = ("Read the blocking tickets from GitHub",)

    async def perform(self, number: int) -> None:
        async with self.part(self.PARTS[0]):
            blockers = await self.github.issue.blocked_by(number)
        open_blockers = [
            f"#{ticket.number} {ticket.title}" for ticket in blockers if ticket.state == "open"
        ]
        if open_blockers:
            raise FlowError(f"#{number} is blocked by open tickets: {', '.join(open_blockers)}")
