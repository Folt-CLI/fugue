"""The steps of the M flow, in the order they run.

An M is a Feature, a Bug or a Maintenance ticket. The flow reads it, offers versions of its logic,
writes the one the developer accepts into the ticket and creates the unit tickets that build it.
All the nodes live in one module, so that steps that lead back to each other can name each other
without a circular import.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic_graph import BaseNode, End, GraphRunContext

from fugue.core.flow import (
    CheckNoUnits,
    FlowDeps,
    GatherBuildsOn,
    MoveStatus,
    PublishDocuments,
    ReadBlockers,
    ReadDetails,
    ReadTicket,
    Step,
)
from fugue.core.work.config import WorkConfig
from fugue.core.work.logic.state import LogicState
from fugue.core.work.logic.versions import VersionAnswer
from fugue.core.work.result import WorkResult
from fugue.core.work.route import Route, Tier
from fugue.errors import FlowError

Deps = FlowDeps[WorkConfig]
Context = GraphRunContext[LogicState, Deps]


class LogicStep(Step[LogicState, Deps, WorkResult]):
    """The base of the steps of this flow: it only fixes the types."""


@dataclass
class ReadTicketNode(LogicStep):
    """Read the M, and stop before anything changes if it cannot be worked: it is not at S0, it is
    blocked, it already has units, or a ticket it builds on cannot be read."""

    name = "Read the ticket"

    @classmethod
    def parts(cls, config: Any) -> tuple[str, ...]:
        return (
            *ReadTicket.PARTS,
            *ReadDetails.PARTS,
            *ReadBlockers.PARTS,
            *CheckNoUnits.PARTS,
            *GatherBuildsOn.PARTS,
        )

    async def act(self, state: LogicState, deps: Deps) -> str:
        state.ticket = await ReadTicket(deps.github, deps.reporter).perform(state.number)
        state.details = await ReadDetails(deps.github, deps.reporter).perform(state.number)
        if Route.tier(state.number, state.ticket.issue_type) is not Tier.LOGIC:
            raise FlowError(
                f"#{state.number} is a {state.ticket.issue_type}, not a Feature, Bug or Maintenance"
            )
        self._check_status(state, deps)
        await ReadBlockers(deps.github, deps.reporter).perform(state.number)
        await CheckNoUnits(deps.github, deps.reporter).perform(state.ticket)
        state.builds_on = await GatherBuildsOn(deps.github, deps.reporter).perform(state.ticket)
        return f"#{state.ticket.number} {state.ticket.title}"

    @staticmethod
    def _check_status(state: LogicState, deps: Deps) -> None:
        """Work only starts on a ticket that is still to do. A ticket the project does not know
        has no status to check; moving the status will say so."""
        status = state.details.get("Status")
        if status and status != deps.config.todo_status:
            raise FlowError(
                f"#{state.number} is {status}: only a ticket that is {deps.config.todo_status} "
                f"can be started"
            )

    async def run(self, ctx: Context) -> StartAnalysisNode:
        await self.execute(ctx)
        return StartAnalysisNode()


@dataclass
class StartAnalysisNode(LogicStep):
    """Move the M to S1, once every check has passed."""

    name = "Start the analysis"

    async def act(self, state: LogicState, deps: Deps) -> str:
        change = await MoveStatus(deps.github, deps.reporter).perform(
            state.number, field=deps.config.status_field, to=deps.config.analysis_status
        )
        if change is None:
            return "skipped"
        state.started = True
        state.status = change.value
        return f"{change.field} = {change.value}"

    async def run(self, ctx: Context) -> AnalyseNode:
        await self.execute(ctx)
        return AnalyseNode()


@dataclass
class AnalyseNode(LogicStep):
    """The analysis agent writes versions of the logic. Each is attached to the M as
    `logic_<n>.md`, numbered after the ones already there, and the Analysis section compares them.
    The Solution is not touched: it is written when the developer accepts a version."""

    name = "Write the versions"
    PARTS = ("Run the analysis agent",)

    @classmethod
    def parts(cls, config: Any) -> tuple[str, ...]:
        return (*cls.PARTS, *PublishDocuments.PARTS)

    async def act(self, state: LogicState, deps: Deps) -> str:
        names = [item.name for item in await deps.github.artifact.list(state.number)]
        first = VersionAnswer.next_number(names)
        async with self.part(deps, self.PARTS[0]):
            analysis = await state.agents.analyse(state, deps.reporter, first=first)
        await PublishDocuments(deps.github, deps.reporter).perform(
            state.number,
            "Analysis",
            analysis.section,
            {version.file: version.text for version in analysis.versions},
        )
        state.versions += analysis.versions
        return ", ".join(version.file for version in analysis.versions)

    async def run(self, ctx: Context) -> Finish:
        await self.execute(ctx)
        return Finish()


@dataclass
class Finish(BaseNode[LogicState, Deps, WorkResult]):
    """The end of the flow: gather what the run left behind."""

    async def run(self, ctx: Context) -> End[WorkResult]:
        state = ctx.state
        return End(
            WorkResult(
                repository=ctx.deps.github.slug, ticket=state.read_ticket, status=state.status
            )
        )


PIPELINE: tuple[type[LogicStep], ...] = (ReadTicketNode, StartAnalysisNode, AnalyseNode)
"""The steps of the flow in order, as the checklist lists them."""

__all__: list[Any] = [
    "PIPELINE",
    "AnalyseNode",
    "Finish",
    "LogicStep",
    "ReadTicketNode",
    "StartAnalysisNode",
]
