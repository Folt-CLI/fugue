"""The base of the reusable pieces of a flow."""

import re

from githubkit.exception import RequestError

from fugue.core.github import Github
from fugue.core.reporting import Part, Reporter
from fugue.errors import GitHubError
from fugue.models import Ticket


class Action:
    """One thing a flow does, with explicit inputs and a result.

    An action knows nothing about any flow: not its state, not its configuration, not what
    comes next. A flow's node adapts it: it reads what the action needs from the state, calls
    `perform`, and keeps what comes back. That way every flow shares the same actions.
    """

    def __init__(self, github: Github, reporter: Reporter) -> None:
        self.github = github
        self.reporter = reporter

    def part(self, name: str) -> Part:
        """A real operation of the step this action runs in, reported as a part of it. Name it in
        the action's `PARTS` too, so the step can list it before it runs."""
        return Part(self.reporter, name)

    def _reference(self, ticket: Ticket) -> str:
        """`#N` for a ticket of this repository, `owner/repo#N` for one of another, because a bare
        number would point to a different ticket there."""
        match = re.match(r"https://[^/]+/([^/]+/[^/]+)/", ticket.url)
        if match is None or match.group(1).casefold() == self.github.slug.casefold():
            return f"#{ticket.number}"
        return f"{match.group(1)}#{ticket.number}"

    async def _not_done(self, number: int, *, field: str, done: str) -> str | None:
        try:
            item = await self.github.project.item(number, columns=(field,))
        except (GitHubError, RequestError) as error:
            reason = str(error) or type(error).__name__
            return f"cannot be read: {reason}"

        status = next(
            (value for key, value in item.fields.items() if key.casefold() == field.casefold()),
            None,
        )
        if not status:
            return "no status"
        return None if status == done else status
