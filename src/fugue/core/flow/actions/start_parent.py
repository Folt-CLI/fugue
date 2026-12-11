"""Move an M to the implementation status when its first unit starts."""

from fugue.core.flow.actions.action import Action
from fugue.core.flow.actions.move_status import MoveStatus
from fugue.core.reporting import Message
from fugue.errors import GitHubError
from fugue.models import FieldChange, Ticket


class StartParent(Action):
    async def perform(
        self, parent: Ticket | None, *, field: str, ready: str, started: str, strict: bool = False
    ) -> FieldChange | None:
        """Set the M's `field` to `started` when it is at `ready`, and leave it at any other status.

        A unit with no M changes nothing. A failure to read or set the M's status is a warning, not
        an error, unless the caller requires the M's status to move before work goes on."""
        if parent is None:
            return None
        try:
            status = (await self.github.project.item(parent.number)).fields.get(field)
            if status != ready:
                return None
            return await MoveStatus(self.github, self.reporter).perform(
                parent.number, field=field, to=started
            )
        except GitHubError as error:
            if strict:
                raise
            await self.reporter.report(
                Message(
                    text=f"The status of #{parent.number} was not moved: {error}", level="warning"
                )
            )
            return None
