"""Decide whether a ticket can be delivered as an M or a standalone unit."""

from enum import StrEnum

from fugue.core.flow.actions.action import Action
from fugue.errors import FlowError
from fugue.models import Ticket


class DeliveryKind(StrEnum):
    M = "m"
    STANDALONE_UNIT = "standalone_unit"


class DecideDelivery(Action):
    PARTS = ("Read the parent from GitHub",)

    async def perform(self, ticket: Ticket) -> DeliveryKind:
        # `core.work` imports the flow package, so importing Route here avoids a cycle.
        from fugue.core.work.route import Route, Tier

        tier = Route.TIERS.get(ticket.issue_type)
        if tier is Tier.LOGIC:
            return DeliveryKind.M
        if tier is not Tier.UNIT:
            reason = f"is of type {ticket.issue_type}" if ticket.issue_type else "has no issue type"
            raise FlowError(
                f"#{ticket.number} {reason}: only an M or a standalone unit is delivered"
            )

        async with self.part(self.PARTS[0]):
            parent = await self.github.issue.parent(ticket.number)
        if parent is None:
            return DeliveryKind.STANDALONE_UNIT

        parent_tier = Route.TIERS.get(parent.issue_type)
        if parent_tier in (Tier.EPIC, Tier.QUESTION):
            return DeliveryKind.STANDALONE_UNIT
        if parent_tier is Tier.LOGIC:
            raise FlowError(
                f"#{ticket.number} is a unit of {parent.issue_type} #{parent.number}: "
                f"it is delivered with its M, so deliver #{parent.number}"
            )
        parent_type = parent.issue_type or "ticket with no type"
        raise FlowError(
            f"#{ticket.number}'s parent #{parent.number} is a {parent_type}: "
            "a unit's parent must be a Feature, Bug, Maintenance, Epic, Question or Incident"
        )
