"""Create tickets under a parent, with their links and project fields."""

import asyncio
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from fugue.core.flow.actions.action import Action
from fugue.core.reporting import Message
from fugue.errors import FlowError, FugueError, GitHubError
from fugue.models import Ticket


class NewTicket(BaseModel):
    """A ticket to create. `depends_on` are the positions, from 1, of the tickets in the same list
    that block it."""

    model_config = ConfigDict(frozen=True)

    title: str
    body: str
    type: str
    size: str
    component: str
    depends_on: tuple[int, ...] = ()


class CreateTickets(Action):
    PARTS = ("Create the tickets on GitHub",)

    RETRIES = 5
    WAIT = 2.0
    """A new ticket reaches the project a moment after it is made, so setting its fields is tried
    again for as long as the project does not have it yet."""

    async def perform(
        self,
        parent: Ticket,
        tickets: Sequence[NewTicket],
        *,
        created: list[Ticket],
        status_field: str,
        status: str,
    ) -> list[Ticket]:
        """Create the tickets in order, each as a sub-issue of `parent` with its type, the parent's
        milestone and assignees, its blockers, and its Size, Component and status on the project.

        Each ticket is added to `created` as soon as it exists, so a failure half way leaves the
        caller knowing which exist. It is not retried: the error names them."""
        async with self.part(self.PARTS[0]) as part:
            for position, new in enumerate(tickets, 1):
                try:
                    ticket = await self.github.issue.create(
                        new.title,
                        new.body,
                        type=new.type,
                        milestone=parent.milestone,
                        assignees=parent.assignees,
                        parent=parent,
                    )
                    created.append(ticket)
                    for needed in new.depends_on:
                        await self.github.issue.block(ticket.number, created[needed - 1])
                    await self._fields(ticket.number, new, status_field, status)
                except FugueError as error:
                    raise FlowError(self._failure(position, new, error, created)) from error
            part.detail = ", ".join(f"#{ticket.number}" for ticket in created)
        return created

    async def _fields(self, number: int, new: NewTicket, status_field: str, status: str) -> None:
        if self.github.config.project is None:
            await self.reporter.report(
                Message(
                    text=f"No project is set, so #{number} has no Size, Component or status.",
                    level="warning",
                )
            )
            return
        for field, value in (
            ("Size", new.size),
            ("Component", new.component),
            (status_field, status),
        ):
            await self._set(number, field, value)

    async def _set(self, number: int, field: str, value: str) -> None:
        for attempt in range(self.RETRIES):
            try:
                await self.github.project.set(number, field, value)
                return
            except GitHubError as error:
                if "is not on project" not in str(error) or attempt == self.RETRIES - 1:
                    raise
                await asyncio.sleep(self.WAIT)

    @staticmethod
    def _failure(position: int, new: NewTicket, error: Exception, created: list[Ticket]) -> str:
        exist = ", ".join(f"#{ticket.number}" for ticket in created) or "none"
        return (
            f"ticket {position} ({new.title!r}) could not be made complete: {error}. "
            f"The tickets that exist: {exist}"
        )
