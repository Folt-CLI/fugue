"""Pick a batch from the current status and blockers of an M's units."""

from dataclasses import dataclass, replace
from graphlib import CycleError, TopologicalSorter
from heapq import heapify, heappop, heappush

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
    builds_on: tuple[int, ...] = ()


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

        remaining = {unit.ticket.number: unit for unit in units if unit.status != done}
        blockers: dict[int, list[tuple[int | None, str]]] = {}
        async with self.part(self.PARTS[2]):
            for number in remaining:
                blocking = []
                for blocker in await self.github.issue.blocked_by(number):
                    if blocker.state == "closed":
                        continue
                    reference = self._reference(blocker)
                    local = reference.startswith("#")
                    if local and blocker.number in done_numbers:
                        continue
                    dependency = blocker.number if local and blocker.number in remaining else None
                    blocking.append((dependency, f"{reference} {blocker.title}"))
                blockers[number] = blocking

        dependencies = {
            number: {dependency for dependency, _ in blocking if dependency is not None}
            for number, blocking in blockers.items()
        }
        continued = {number for number, unit in remaining.items() if unit.continued}
        order = self._order(parent.number, dependencies, continued)
        selected: dict[int, BatchUnit] = {}
        blocked: list[BlockedUnit] = []
        for number in order:
            if len(selected) == batch_size:
                break
            unit = remaining[number]
            unmet = tuple(
                label
                for dependency, label in blockers[number]
                if dependency is None or dependency not in selected
            )
            if unmet:
                blocked.append(BlockedUnit(unit.ticket, unmet))
            else:
                builds_on = tuple(
                    earlier for earlier in selected if earlier in dependencies[number]
                )
                selected[number] = replace(unit, builds_on=builds_on)
        return Batch(tuple(selected.values()), done_units, tuple(blocked))

    @classmethod
    def _order(cls, parent: int, dependencies: dict[int, set[int]], first: set[int]) -> list[int]:
        """Every unit after its blockers. Among the ready units, those in `first` come before
        the rest: their unpushed commits can only be checked and pushed in the same batch."""
        graph = TopologicalSorter(dependencies)
        try:
            graph.prepare()
        except CycleError:
            cycle_units = ", ".join(
                f"#{number}"
                for number in sorted(dependencies)
                if cls._in_cycle(number, dependencies)
            )
            raise FlowError(
                f"the units of #{parent} block each other in a cycle: {cycle_units}"
            ) from None

        ready = [(number not in first, number) for number in graph.get_ready()]
        heapify(ready)
        order = []
        while ready:
            _, number = heappop(ready)
            order.append(number)
            graph.done(number)
            for released in graph.get_ready():
                heappush(ready, (released not in first, released))
        return order

    @staticmethod
    def _in_cycle(number: int, dependencies: dict[int, set[int]]) -> bool:
        pending = list(dependencies[number])
        seen = set()
        while pending:
            blocker = pending.pop()
            if blocker == number:
                return True
            if blocker not in seen:
                seen.add(blocker)
                pending.extend(dependencies[blocker])
        return False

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
