"""Find which units of an M are not done yet."""

from fugue.core.flow.actions.action import Action
from fugue.errors import GitHubError
from fugue.models import Ticket


class UnitsLeft(Action):
    async def perform(self, parent: Ticket, unit: Ticket, *, field: str, done: str) -> list[Ticket]:
        """The open sub-issues of `parent`, other than `unit`, whose `field` is not `done`.

        A closed sub-issue is finished already. One whose status cannot be read counts as left,
        because it is not known to be done."""
        left: list[Ticket] = []
        for sibling in await self.github.issue.sub_issues(parent.number):
            if sibling.number == unit.number or sibling.state == "closed":
                continue
            try:
                status = (await self.github.project.details(sibling.number)).fields.get(field)
            except GitHubError:
                status = None
            if status != done:
                left.append(sibling)
        return left
