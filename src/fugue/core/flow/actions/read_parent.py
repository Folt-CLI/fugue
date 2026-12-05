"""Read a unit's M parent; an Epic or L parent is only a grouping."""

import re

from fugue.core.flow.actions.action import Action
from fugue.core.flow.actions.gather_builds_on import GatherBuildsOn
from fugue.core.reporting import Message
from fugue.errors import FlowError
from fugue.models import Ticket


class ReadParent(Action):
    PARTS = ("Read the parent from GitHub", "Check what it builds on")

    BUILDS_ON = re.compile(r"Builds on[:\s]+((?:#\d+[,\s]*(?:and\s+)?)+)", re.IGNORECASE)

    async def perform(self, unit: Ticket) -> Ticket | None:
        """The M parent of a unit, or None when it has no M: a unit may stand alone or under an
        Epic or L grouping, and then it is its own delivery. An M parent must be open. An M
        that builds on another M waits until that one is closed, since its branch would be missing
        that code."""
        # Imported here: `core.work` uses the flow package, so the route cannot be a top import.
        from fugue.core.work.route import Route, Tier

        async with self.part(self.PARTS[0]):
            parent = await self.github.issue.parent(unit.number)
        if parent is None:
            await self.reporter.report(
                Message(text=f"#{unit.number} has no parent: it is its own delivery")
            )
            return None
        if Route.TIERS.get(parent.issue_type) in (Tier.EPIC, Tier.QUESTION):
            await self.reporter.report(
                Message(
                    text=f"#{unit.number} is under {parent.issue_type} #{parent.number}, "
                    "which only groups it: it is its own delivery"
                )
            )
            return None
        if not Route.is_logic(parent.issue_type):
            kind = parent.issue_type or "ticket with no type"
            raise FlowError(
                f"#{unit.number}'s parent #{parent.number} is a {kind}: "
                "a unit's parent must be a Feature, Bug, Maintenance, Epic, Question or Incident"
            )
        if parent.state == "closed":
            raise FlowError(f"#{parent.number} is closed: reopen it to work on #{unit.number}")
        async with self.part(self.PARTS[1]) as part:
            earlier_numbers = self._builds_on(parent.body)
            part.detail = ", ".join(f"#{n}" for n in earlier_numbers) or "nothing"
            for number in earlier_numbers:
                earlier = await self.github.issue.get(number)
                if earlier.state == "open":
                    raise FlowError(
                        f"#{parent.number} builds on #{number}, which is not closed yet: its "
                        f"code is not on the base branch, so wait until #{number} is merged"
                    )
        await self.reporter.report(
            Message(text=f"Part of #{parent.number} {parent.title} ({parent.issue_type})")
        )
        return parent

    @classmethod
    def _builds_on(cls, body: str) -> list[int]:
        found = [int(n) for m in cls.BUILDS_ON.findall(body) for n in re.findall(r"#(\d+)", m)]
        return list(dict.fromkeys([*found, *GatherBuildsOn.numbers(body)]))
