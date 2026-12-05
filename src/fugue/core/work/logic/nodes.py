"""The steps of the M flow, in the order they run.

An M is a Feature, a Bug or a Maintenance ticket. The flow reads it, offers versions of its logic,
writes the one the developer accepts into the ticket and creates the unit tickets that build it.
All the nodes live in one module, so that steps that lead back to each other can name each other
without a circular import.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from pydantic_graph import BaseNode, End, GraphRunContext

from fugue.core.flow import (
    CheckNoUnits,
    CreateTickets,
    FlowDeps,
    GatherBuildsOn,
    MoveStatus,
    NewTicket,
    PublishDocuments,
    ReadBlockers,
    ReadDetails,
    ReadTicket,
    Sections,
    Step,
    WriteSection,
)
from fugue.core.reporting import PERMISSION, Answer, Ask, Chat, OutlineChanged, PlannedStep
from fugue.core.work.config import WorkConfig
from fugue.core.work.logic.solution import Solution
from fugue.core.work.logic.state import LogicState, QuestionContext
from fugue.core.work.logic.versions import Version, VersionAnswer
from fugue.core.work.question.idea import IdeaFiles
from fugue.core.work.result import WorkResult
from fugue.core.work.route import Route, Tier
from fugue.errors import FlowError, FlowStopped

Deps = FlowDeps[WorkConfig]
Context = GraphRunContext[LogicState, Deps]


class LogicStep(Step[LogicState, Deps, WorkResult]):
    """The base of the steps of this flow: it only fixes the types."""


class VersionStep(LogicStep):
    """A step that has the analysis agent write versions, which `write_versions` attaches."""

    AGENT = "Run the analysis agent"

    @classmethod
    def parts(cls, config: Any) -> tuple[str, ...]:
        return (cls.AGENT, *PublishDocuments.PARTS)

    async def write_versions(self, state: LogicState, deps: Deps, request: str = "") -> str:
        """Have the agent write versions, numbered after the `logic_<n>.md` files already on the
        ticket, attach them and write the Analysis. Returns the names of the new files."""
        names = [item.name for item in await deps.github.artifact.list(state.number)]
        first = VersionAnswer.next_number(names)
        async with self.part(deps, self.AGENT):
            analysis = await state.agents.analyse(
                state, deps.reporter, first=first, request=request
            )
        await PublishDocuments(deps.github, deps.reporter).perform(
            state.number,
            "Analysis",
            analysis.section,
            {version.file: version.text for version in analysis.versions},
        )
        state.versions += analysis.versions
        state.recommended = VersionAnswer.recommended(analysis.section)
        return ", ".join(version.file for version in analysis.versions)


@dataclass
class ReadTicketNode(LogicStep):
    """Read the M, and stop before anything changes if it cannot be worked: it is not at S0, it is
    blocked, it already has units, or a ticket it builds on cannot be read."""

    name = "Read the ticket"
    PARENT_QUESTION = "Read the parent Question and its current idea"

    @classmethod
    def parts(cls, config: Any) -> tuple[str, ...]:
        return (
            *ReadTicket.PARTS,
            *ReadDetails.PARTS,
            *ReadBlockers.PARTS,
            *CheckNoUnits.PARTS,
            *GatherBuildsOn.PARTS,
            cls.PARENT_QUESTION,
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
        state.question = await self._read_question(state.number, deps)
        await deps.reporter.report(OutlineChanged(steps=outline(deps.config)))
        return f"#{state.ticket.number} {state.ticket.title}"

    async def _read_question(self, number: int, deps: Deps) -> QuestionContext | None:
        async with self.part(deps, self.PARENT_QUESTION) as part:
            parent = await deps.github.issue.parent(number)
            if parent is None or parent.issue_type != "Question":
                part.detail = "No parent Question"
                return None
            path = urlsplit(parent.url).path.strip("/").split("/")
            repository = (path[0], path[1]) if path[2:] == ["issues", str(parent.number)] else None
            idea = await IdeaFiles(
                deps.github.artifact, parent.number, repository=repository
            ).current()
            reference = (
                f"{'/'.join(repository)}#{parent.number}" if repository else f"#{parent.number}"
            )
            part.detail = f"{reference} {parent.title}"
            if idea is not None:
                part.detail += f" ({idea.name})"
            return QuestionContext(ticket=parent, idea=idea)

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
class AnalyseNode(VersionStep):
    """The analysis agent writes versions of the logic. Each is attached to the M as
    `logic_<n>.md`, numbered after the ones already there, and the Analysis section compares them.
    The Solution is not touched: it is written when the developer accepts a version.

    When versions are already attached and none was accepted, the developer first decides whether
    to choose among them, without running the agent, or to analyse again."""

    name = "Write the versions"
    CHOOSE = "Choose among them"
    AGAIN = "Analyse again"

    async def act(self, state: LogicState, deps: Deps) -> str:
        solution = Sections.get(state.read_ticket.body, "Solution") or ""
        if not solution.startswith("**Selected:**"):
            versions = await self._attached(state, deps)
            if versions:
                analysis = Sections.get(state.read_ticket.body, "Analysis") or ""
                recommended = VersionAnswer.recommended(analysis)
                if await self._chooses(deps, versions, recommended):
                    state.versions = versions
                    state.recommended = recommended
                    return ", ".join(version.file for version in versions)
        return await self.write_versions(state, deps)

    @staticmethod
    async def _attached(state: LogicState, deps: Deps) -> list[Version]:
        """The versions in the `logic_<n>.md` files on the ticket, in the order of their numbers."""
        files = sorted(
            (int(match.group(1)), item.number)
            for item in await deps.github.artifact.list(state.number)
            if (match := VersionAnswer.FILE.match(item.name))
        )
        return [
            VersionAnswer.attached(
                number, (await deps.github.artifact.get(state.number, artifact)).body
            )
            for number, artifact in files
        ]

    async def _chooses(self, deps: Deps, versions: list[Version], recommended: int | None) -> bool:
        lines = [
            f"- `{v.file}`: {v.name}{' (recommended)' if v.number == recommended else ''}"
            for v in versions
        ]
        answer = await deps.reporter.ask(
            Ask(
                text="Choose among the attached versions, or analyse again?",
                body="\n".join(lines),
                options=(self.CHOOSE, self.AGAIN),
                default=self.CHOOSE,
            )
        )
        return answer.value == self.CHOOSE

    async def run(self, ctx: Context) -> DecideNode:
        await self.execute(ctx)
        return DecideNode()


@dataclass
class DecideNode(VersionStep):
    """The developer decides. They pick a version and accept it, give another idea or a note on a
    version, which the agent writes as a new version, or stop. It goes on until a version is
    accepted. Every question here is a decision, so `--auto` never answers one."""

    name = "Choose a version"
    OTHER = "Another idea"
    NOTE = "A note on a version"
    STOP = "Stop"

    async def act(self, state: LogicState, deps: Deps) -> str:
        while True:
            labels = {self._label(state, version): version for version in state.versions}
            choice = (await self._ask(state, deps, labels)).value
            if choice in labels:
                version = labels[choice]
                if await self._accepts(deps, version):
                    state.accepted = version
                    return version.file
            elif choice == self.OTHER:
                idea = await self._write(deps, "Describe your idea for another version.")
                await self.write_versions(state, deps, f"The developer's idea:\n\n{idea}")
            elif choice == self.NOTE:
                version = labels[(await self._which(deps, labels)).value]
                note = await self._write(deps, f"What should change in {version.file}?")
                await self.write_versions(
                    state, deps, f"A note on `{version.file}` from the developer:\n\n{note}"
                )
            else:
                raise FlowStopped(
                    f"Stopped while choosing a version. The versions stay attached to "
                    f"#{state.number}."
                )

    async def _ask(self, state: LogicState, deps: Deps, labels: dict[str, Version]) -> Answer:
        return await deps.reporter.ask(
            Ask(
                text="Which version?",
                body=self._summary(state),
                options=(*labels, self.OTHER, self.NOTE, self.STOP),
                default=self._default(state, labels),
            )
        )

    async def _which(self, deps: Deps, labels: dict[str, Version]) -> Answer:
        return await deps.reporter.ask(
            Ask(
                text="Which version is the note about?",
                options=tuple(labels),
                default=next(iter(labels)),
            )
        )

    @staticmethod
    async def _write(deps: Deps, text: str) -> str:
        return (await deps.reporter.ask(Chat(text=text))).value

    @staticmethod
    async def _accepts(deps: Deps, version: Version) -> bool:
        answer = await deps.reporter.ask(
            Ask(
                text=f"Accept {version.file}?",
                body=version.text,
                options=("yes", "no"),
                default="yes",
            )
        )
        return answer.value == "yes"

    @staticmethod
    def _label(state: LogicState, version: Version) -> str:
        recommended = " (recommended)" if version.number == state.recommended else ""
        return f"{version.file}: {version.name}{recommended}"

    @classmethod
    def _default(cls, state: LogicState, labels: dict[str, Version]) -> str:
        for label, version in labels.items():
            if version.number == state.recommended:
                return label
        return next(iter(labels))

    @staticmethod
    def _summary(state: LogicState) -> str:
        return "\n".join(f"- `{v.file}`: {v.name}" for v in state.versions)

    async def run(self, ctx: Context) -> WriteSolutionNode:
        await self.execute(ctx)
        return WriteSolutionNode()


@dataclass
class WriteSolutionNode(LogicStep):
    """Write the accepted version into the Solution: its flow, rules, edge cases and numbered
    constraints. The units are built from the Solution and the Analysis and Details are left as
    they are."""

    name = "Write the Solution"

    @classmethod
    def parts(cls, config: Any) -> tuple[str, ...]:
        return WriteSection.PARTS

    async def act(self, state: LogicState, deps: Deps) -> str:
        version = state.accepted
        if version is None:
            raise FlowError(f"no version has been accepted for #{state.number}")
        text = Solution.build(version, "the developer", date.today())
        state.ticket = await WriteSection(deps.github, deps.reporter).perform(
            state.number, "Solution", text
        )
        return f"{version.file} is the Solution of #{state.number}"

    async def run(self, ctx: Context) -> ProposeUnitsNode:
        await self.execute(ctx)
        return ProposeUnitsNode()


@dataclass
class ProposeUnitsNode(LogicStep):
    """The Delegator splits the Solution into units. Nothing is created yet: the developer
    confirms the list first."""

    name = "Propose the units"
    PARTS = ("Run the delegator",)

    @classmethod
    def parts(cls, config: Any) -> tuple[str, ...]:
        return cls.PARTS

    async def act(self, state: LogicState, deps: Deps) -> str:
        async with self.part(deps, self.PARTS[0]):
            state.proposals = await state.agents.delegate(state, deps.reporter)
        return f"{len(state.proposals)} units"

    async def run(self, ctx: Context) -> CreateUnitsNode:
        await self.execute(ctx)
        return CreateUnitsNode()


@dataclass
class CreateUnitsNode(LogicStep):
    """The developer confirms the list, and the units are created: each a sub-issue of the M with
    its type, milestone, assignees, blockers, Size and Component, and Status To Do. A Units table
    with their numbers is added to the M's Solution. The confirmation is a permission, so `--auto`
    approves it. A failure half way stops the run and names the tickets that exist."""

    name = "Create the units"
    checkpoint = False

    @classmethod
    def parts(cls, config: Any) -> tuple[str, ...]:
        return (*CreateTickets.PARTS, *WriteSection.PARTS)

    async def act(self, state: LogicState, deps: Deps) -> str:
        if not state.proposals:
            raise FlowError(f"the delegator proposed no unit for #{state.number}")
        answer = await deps.reporter.ask(
            Ask(
                text=f"Create these {len(state.proposals)} units under #{state.number}?",
                body=self._table(
                    state, ["Unit", "Title", "Type", "Size", "Component", "Depends on"]
                ),
                options=("yes", "no"),
                default="yes",
                tags=(PERMISSION,),
            )
        )
        if answer.value != "yes":
            raise FlowStopped(
                f"Stopped before the units were created. The Solution stays on #{state.number}."
            )
        await CreateTickets(deps.github, deps.reporter).perform(
            state.read_ticket,
            [
                NewTicket(
                    title=unit.title,
                    body=unit.body,
                    type=unit.type,
                    size=unit.size,
                    component=unit.component,
                    depends_on=unit.depends_on,
                )
                for unit in state.proposals
            ],
            created=state.units,
            status_field=deps.config.status_field,
            status=deps.config.todo_status,
        )
        solution = Sections.get(state.read_ticket.body, "Solution") or ""
        units = self._units(state)
        state.ticket = await WriteSection(deps.github, deps.reporter).perform(
            state.number, "Solution", f"{solution}\n\n### Units\n\n{units}"
        )
        return ", ".join(f"#{unit.number}" for unit in state.units)

    @staticmethod
    def _table(state: LogicState, head: list[str]) -> str:
        rows = [f"| {' | '.join(head)} |", f"| {' | '.join('---' for _ in head)} |"]
        rows += [
            f"| {u.number} | {u.title} | {u.type} | {u.size} | {u.component} | {u.depends} |"
            for u in state.proposals
        ]
        return "\n".join(rows)

    @staticmethod
    def _units(state: LogicState) -> str:
        rows = ["| Ticket | Title | Type | Size | Depends on |", "| --- | --- | --- | --- | --- |"]
        for unit, ticket in zip(state.proposals, state.units, strict=True):
            needs = ", ".join(f"#{state.units[n - 1].number}" for n in unit.depends_on) or "none"
            rows.append(
                f"| #{ticket.number} | {unit.title} | {unit.type} | {unit.size} | {needs} |"
            )
        return "\n".join(rows)

    async def run(self, ctx: Context) -> MarkReadyNode:
        await self.execute(ctx)
        return MarkReadyNode()


@dataclass
class MarkReadyNode(LogicStep):
    """Move the M to S2: its logic is decided and its units exist, ready for the unit flow."""

    name = "Mark ready for implementation"

    async def act(self, state: LogicState, deps: Deps) -> str:
        change = await MoveStatus(deps.github, deps.reporter).perform(
            state.number, field=deps.config.status_field, to=deps.config.ready_status
        )
        if change is None:
            return "skipped"
        state.status = change.value
        return f"{change.field} = {change.value}"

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


PIPELINE: tuple[type[LogicStep], ...] = (
    ReadTicketNode,
    StartAnalysisNode,
    AnalyseNode,
    DecideNode,
    WriteSolutionNode,
    ProposeUnitsNode,
    CreateUnitsNode,
    MarkReadyNode,
)
"""The steps of the flow in order, as the checklist lists them."""


def outline(config: Any) -> tuple[PlannedStep, ...]:
    """The steps of the flow, as a checklist lists them."""
    return tuple(PlannedStep(name=node.name, parts=node.parts(config)) for node in PIPELINE)


__all__: list[Any] = [
    "PIPELINE",
    "AnalyseNode",
    "CreateUnitsNode",
    "DecideNode",
    "Finish",
    "LogicStep",
    "MarkReadyNode",
    "ProposeUnitsNode",
    "ReadTicketNode",
    "StartAnalysisNode",
    "WriteSolutionNode",
]
