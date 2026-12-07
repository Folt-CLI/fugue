"""Check that a standalone unit is Done."""

from fugue.core.flow.actions.action import Action
from fugue.errors import FlowError
from fugue.models import Ticket


class CheckUnitDone(Action):
    PARTS = ("Read the status of the unit",)

    async def perform(self, unit: Ticket, *, field: str, done: str) -> None:
        if self.github.config.project is None:
            raise FlowError(
                f"No project is set, so the status of #{unit.number} cannot be checked. "
                "Set one with --project, GITHUB_PROJECT, or `fugue config set github.project N`."
            )

        async with self.part(self.PARTS[0]) as part:
            reason = await self._not_done(unit.number, field=field, done=done)
            part.detail = done if reason is None else reason

        if reason is not None:
            raise FlowError(f"#{unit.number} is not {done} ({reason})")
