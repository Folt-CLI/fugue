"""Write one section of a ticket's body."""

from fugue.core.flow.actions.action import Action
from fugue.core.flow.sections import Sections
from fugue.models import Ticket


class WriteSection(Action):
    PARTS = ("Write the section on GitHub",)

    async def perform(self, number: int, section: str, text: str) -> Ticket:
        """Replace the text under `## <section>` in the ticket's body and read the ticket again,
        so the flow goes on with what is on GitHub. The other sections are left as they are."""
        async with self.part(self.PARTS[0]):
            ticket = await self.github.issue.get(number)
            return await self.github.issue.edit(
                number, body=Sections.put(ticket.body, section, text)
            )
