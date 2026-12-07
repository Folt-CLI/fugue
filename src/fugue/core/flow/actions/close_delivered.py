"""Close the tickets delivered by a merged pull request."""

from githubkit.exception import RequestError

from fugue.core.flow.actions.action import Action
from fugue.core.flow.actions.check_units_done import UnitsCheck
from fugue.core.flow.actions.decide_delivery import DeliveryKind
from fugue.core.reporting import Message
from fugue.errors import FlowError, GitHubError
from fugue.models import PullRequest, Ticket


class CloseDelivered(Action):
    PARTS = ("Close the delivered tickets",)

    async def perform(
        self,
        pull: PullRequest,
        ticket: Ticket,
        *,
        kind: DeliveryKind,
        units: UnitsCheck | None,
        base: str | None,
        disposition_field: str,
        unit_disposition: str,
        parent_disposition: str,
        status_field: str,
        done: str,
    ) -> list[int]:
        """Return the numbers of delivered tickets updated in this run, in order."""
        target = base or await self.github.branch.default()
        if pull.state != "merged" or pull.base != target:
            raise FlowError(
                f"Pull request #{pull.number} is not confirmed merged into {target}, "
                "so no ticket was closed"
            )

        deliveries: list[tuple[int, str]] = []
        if kind is DeliveryKind.M:
            if units is None:
                raise FlowError(f"The counted units of #{ticket.number} are required to close it")
            deliveries.extend((unit.number, unit_disposition) for unit in units.counted)
        deliveries.append((ticket.number, parent_disposition))

        updated: list[int] = []
        async with self.part(self.PARTS[0]):
            for index, (number, disposition) in enumerate(deliveries):
                try:
                    current = await self.github.issue.get(number)
                    is_open = current.state == "open"
                    is_m = kind is DeliveryKind.M and index == len(deliveries) - 1
                    if not is_open and current.state_reason == "not_planned" and not is_m:
                        continue

                    item = await self.github.project.item(
                        number, columns=(disposition_field, status_field)
                    )
                    fields = {key.casefold(): value for key, value in item.fields.items()}
                    current_disposition = fields.get(disposition_field.casefold(), "")
                    if not is_open and current_disposition:
                        continue

                    needs_disposition = current_disposition.casefold() != disposition.casefold()
                    current_status = fields.get(status_field.casefold(), "")
                    needs_status = current_status.casefold() != done.casefold()
                    if is_open and needs_disposition:
                        await self.github.project.set(number, disposition_field, disposition)
                    if needs_status:
                        await self.github.project.set(number, status_field, done)
                    # For a closed ticket, retries depend on Disposition being written last.
                    if not is_open and needs_disposition:
                        await self.github.project.set(number, disposition_field, disposition)
                    if is_open:
                        await self.github.issue.close(number)
                    if needs_disposition or needs_status or is_open:
                        updated.append(number)
                except (GitHubError, RequestError) as error:
                    reason = str(error) or type(error).__name__
                    closed = ", ".join(f"#{n}" for n, _ in deliveries[:index]) or "none"
                    left = ", ".join(f"#{n}" for n, _ in deliveries[index:])
                    raise FlowError(
                        f"Closing stopped at #{number}: {reason}. Closed: {closed}. Left: {left}"
                    ) from error

        updated_tickets = ", ".join(f"#{n}" for n in updated)
        message = f"Closed {updated_tickets}" if updated else "Nothing was left to close"
        await self.reporter.report(Message(text=message))
        return updated
