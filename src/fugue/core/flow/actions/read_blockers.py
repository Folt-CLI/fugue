"""Check the tickets linked as blockers."""

import re

from fugue.core.flow.actions.action import Action
from fugue.core.reporting import Message
from fugue.errors import FlowError, GitHubError
from fugue.models import Ticket


class ReadBlockers(Action):
    PARTS = ("Read the blocking tickets from GitHub",)

    async def perform(
        self, number: int, *, status_field: str | None = None, done_status: str | None = None
    ) -> None:
        """Refuse a ticket that an open ticket blocks. With `status_field` and `done_status`, an
        open blocker that is done and a unit of the same M is passed: its commits are already on
        the branch this ticket will work on."""
        async with self.part(self.PARTS[0]):
            blockers = await self.github.issue.blocked_by(number)
            open_blockers = [ticket for ticket in blockers if ticket.state == "open"]
            passed: list[Ticket] = []
            if open_blockers and status_field and done_status:
                passed = await self._done_in_the_same_m(
                    number, open_blockers, status_field, done_status
                )
        for ticket in passed:
            await self.reporter.report(
                Message(
                    text=f"#{ticket.number} is still open, but it is {done_status} on the same M: "
                    f"it does not block #{number}"
                )
            )
        blocking = [
            f"{self._reference(ticket)} {ticket.title}"
            for ticket in open_blockers
            if ticket not in passed
        ]
        if blocking:
            raise FlowError(f"#{number} is blocked by open tickets: {', '.join(blocking)}")

    async def _done_in_the_same_m(
        self, number: int, blockers: list[Ticket], status_field: str, done_status: str
    ) -> list[Ticket]:
        # Imported here: `core.work` uses the flow package, so the route cannot be a top import.
        from fugue.core.work.route import Route

        parent = await self.github.issue.parent(number)
        if parent is None or not Route.is_logic(parent.issue_type):
            return []
        passed: list[Ticket] = []
        for ticket in blockers:
            if not self._reference(ticket).startswith("#"):
                continue
            theirs = await self.github.issue.parent(ticket.number)
            if theirs is None or theirs.url != parent.url:
                continue
            if await self._status(ticket.number, status_field) == done_status:
                passed.append(ticket)
        return passed

    async def _status(self, number: int, status_field: str) -> str | None:
        """The ticket's status on the project, or None when it cannot be read, so that it blocks."""
        if self.github.config.project is None:
            return None
        try:
            item = await self.github.project.details(number)
        except GitHubError as error:
            await self.reporter.report(
                Message(text=f"Could not read the status of #{number}: {error}", level="warning")
            )
            return None
        return item.fields.get(status_field)

    def _reference(self, ticket: Ticket) -> str:
        """`#N` for a ticket of this repository, `owner/repo#N` for one of another, because a bare
        number would point to a different ticket there."""
        match = re.match(r"https://[^/]+/([^/]+/[^/]+)/", ticket.url)
        if match is None or match.group(1).casefold() == self.github.slug.casefold():
            return f"#{ticket.number}"
        return f"{match.group(1)}#{ticket.number}"
