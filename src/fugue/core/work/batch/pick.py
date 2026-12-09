"""Pick a batch from the current status and blockers of an M's units."""

from dataclasses import dataclass

from githubkit.exception import RequestError

from fugue.core.flow.actions.action import Action
from fugue.core.work.size import Size
from fugue.errors import FlowError, GitHubError
from fugue.models import Ticket


@dataclass(frozen=True)
class BatchUnit:
    ticket: Ticket
    status: str
    size: Size | None
    continued: bool


@dataclass(frozen=True)
class BlockedUnit:
    ticket: Ticket
    blockers: tuple[str, ...]


@dataclass(frozen=True)
class Batch:
    units: tuple[BatchUnit, ...]
    done: tuple[Ticket, ...]
    blocked: tuple[BlockedUnit, ...]

    @property
    def finished(self) -> bool:
        return not self.units and not self.blocked


class PickBatch(Action):
    PARTS = (
        "Read the units from GitHub",
        "Read the status and size of each open unit",
        "Read the blockers of each remaining unit",
    )

    async def perform(
        self, parent: Ticket, *, field: str, done: str, continuing: tuple[str, ...], batch_size: int
    ) -> Batch:
        if self.github.config.project is None:
            raise FlowError(
                f"No project is set, so the status of #{parent.number}'s units cannot be checked. "
                "Set one with --project, GITHUB_PROJECT, or `fugue config set github.project N`."
            )

        async with self.part(self.PARTS[0]) as part:
            tickets = await self.github.issue.sub_issues(parent.number, limit=None)
            part.detail = f"{len(tickets)} found"
            open_units = sorted(
                (ticket for ticket in tickets if ticket.state == "open"),
                key=lambda ticket: ticket.number,
            )

        async with self.part(self.PARTS[1]):
            units = [await self._read_unit(ticket, field, continuing) for ticket in open_units]
        done_units = tuple(unit.ticket for unit in units if unit.status == done)
        done_numbers = {ticket.number for ticket in done_units}

        eligible: list[BatchUnit] = []
        blocked: list[BlockedUnit] = []
        async with self.part(self.PARTS[2]):
            for unit in units:
                if unit.status == done:
                    continue
                blockers = await self.github.issue.blocked_by(unit.ticket.number)
                blocking = []
                for blocker in blockers:
                    if blocker.state == "closed":
                        continue
                    reference = self._reference(blocker)
                    if reference.startswith("#") and blocker.number in done_numbers:
                        continue
                    blocking.append(f"{reference} {blocker.title}")
                if blocking:
                    blocked.append(BlockedUnit(unit.ticket, tuple(blocking)))
                else:
                    eligible.append(unit)
        return Batch(tuple(eligible[:batch_size]), done_units, tuple(blocked))

    async def _read_unit(
        self, ticket: Ticket, field: str, continuing: tuple[str, ...]
    ) -> BatchUnit:
        reference = self._reference(ticket)
        if not reference.startswith("#"):
            raise FlowError(f"Cannot read the status of {reference}: it is in another repository")
        try:
            item = await self.github.project.item(ticket.number, columns=(field, "Size"))
        except (GitHubError, RequestError) as error:
            reason = str(error) or type(error).__name__
            raise FlowError(f"Cannot read the status of {reference}: {reason}") from error
        fields = {key.casefold(): value for key, value in item.fields.items()}
        status = fields.get(field.casefold())
        if not status or not status.strip():
            raise FlowError(f"Cannot read the status of {reference}: no status")
        return BatchUnit(ticket, status, Size.parse(fields.get("size")), status in continuing)
