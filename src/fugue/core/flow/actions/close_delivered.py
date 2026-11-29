"""Close the tickets of a merged M, with their Disposition."""

from fugue.core.flow.actions.action import Action
from fugue.core.reporting import Message
from fugue.models import Ticket


class CloseDelivered(Action):
    async def perform(
        self,
        parent: Ticket,
        *,
        field: str,
        unit_disposition: str,
        parent_disposition: str,
        done_field: str,
        done: str,
    ) -> list[int]:
        """Once the M's pull request is merged: every open unit gets `unit_disposition`, the M
        gets `parent_disposition` and the status `done`, and all of them are closed. Returns the
        numbers closed, units first. A closed unit is left alone."""
        closed: list[int] = []
        for unit in await self.github.issue.sub_issues(parent.number):
            if unit.state == "open":
                await self._close(unit.number, field, unit_disposition)
                closed.append(unit.number)
        await self.github.project.set(parent.number, done_field, done)
        await self._close(parent.number, field, parent_disposition)
        closed.append(parent.number)
        await self.reporter.report(
            Message(text="Closed " + ", ".join(f"#{n}" for n in closed) + " as delivered")
        )
        return closed

    async def _close(self, number: int, field: str, disposition: str) -> None:
        await self.github.project.set(number, field, disposition)
        await self.github.issue.close(number)
