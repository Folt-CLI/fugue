"""Read the ticket texts that govern a delivery."""

from dataclasses import dataclass

from githubkit.exception import RequestError

from fugue.core.flow.actions.action import Action
from fugue.core.flow.actions.gather_builds_on import GatherBuildsOn
from fugue.core.flow.sections import Sections
from fugue.errors import GitHubError
from fugue.models import Ticket


@dataclass(frozen=True)
class ParentTickets:
    texts: dict[int, str]
    skipped: tuple[int, ...]


class ReadParentTickets(Action):
    PARTS = ("Read the parent tickets",)

    async def perform(self, ticket: Ticket) -> ParentTickets:
        from fugue.core.work.route import Route, Tier

        texts: dict[int, str] = {}
        skipped: list[int] = []
        async with self.part(self.PARTS[0]):
            tier = Route.TIERS.get(ticket.issue_type)
            if tier not in (Tier.LOGIC, Tier.UNIT):
                return ParentTickets(texts, ())

            parent = await self.github.issue.parent(ticket.number)
            parent_tier = Route.TIERS.get(parent.issue_type) if parent else None
            numbers = (
                GatherBuildsOn.numbers(ticket.body, ignore_fences=True)
                if tier is Tier.LOGIC
                else []
            )
            if parent and parent_tier in (Tier.EPIC, Tier.QUESTION):
                numbers.append(parent.number)
            elif parent and tier is Tier.UNIT and parent_tier is Tier.LOGIC:
                numbers = [parent.number, *GatherBuildsOn.numbers(parent.body, ignore_fences=True)]

            for number in dict.fromkeys(numbers):
                if number == ticket.number:
                    continue
                try:
                    parent_ticket = await self.github.issue.get(number)
                except (GitHubError, RequestError):
                    skipped.append(number)
                else:
                    summary = (Sections.get(parent_ticket.body, "Summary") or "").strip()
                    solution = (Sections.get(parent_ticket.body, "Solution") or "").strip()
                    texts[number] = "\n\n".join(text for text in (summary, solution) if text)
        return ParentTickets(texts, tuple(skipped))
