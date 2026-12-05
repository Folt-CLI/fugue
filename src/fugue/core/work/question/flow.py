"""Talk through a Question in the screen with its ticket lock held."""

from __future__ import annotations

from asyncio import Lock
from dataclasses import dataclass, field
from pathlib import Path

from pydantic_graph import End, GraphRunContext

from fugue.core.agents.conversation import ConversationSave
from fugue.core.agents.conversation_agent import QuestionConversationAgent
from fugue.core.flow import Flow, FlowDeps, Run, Step, TicketState
from fugue.core.github import Github
from fugue.core.reporting import Ask, OutlineChanged, PlannedStep, Reporter, TicketRead
from fugue.core.work.config import WorkConfig
from fugue.core.work.question.affected_m_tools import AffectedMTicketTools
from fugue.core.work.question.context import QuestionContext
from fugue.core.work.question.experiments import ExperimentFolders, QuestionExperiments
from fugue.core.work.question.idea_tools import QuestionIdeaTools
from fugue.core.work.question.lock import TicketLock
from fugue.core.work.question.m_ticket_tools import QuestionMTicketTools
from fugue.core.work.question.note_tools import QuestionNoteTools
from fugue.core.work.question.status import QuestionStatus
from fugue.core.work.question.tools import QuestionTicketTools
from fugue.core.work.result import WorkResult
from fugue.errors import FlowError, FlowStopped

Deps = FlowDeps[WorkConfig]


@dataclass
class QuestionState(TicketState):
    experiment_directory: Path = field(kw_only=True)
    experiments: QuestionExperiments = field(init=False, repr=False)


@dataclass
class OpenQuestionNode(Step[QuestionState, Deps, WorkResult]):
    """Reopen a closed Question after confirmation and show the ticket."""

    name = "Open the Question"
    checkpoint = False

    async def act(self, state: QuestionState, deps: Deps) -> str:
        if state.read_ticket.state == "closed":
            state.ticket = await deps.github.issue.reopen(state.number)
        ticket = state.read_ticket
        await deps.reporter.report(TicketRead(repository=deps.github.slug, ticket=ticket))
        return f"#{ticket.number} {ticket.title}"

    async def run(self, ctx: GraphRunContext[QuestionState, Deps]) -> DiscussQuestionNode:
        await self.execute(ctx)
        return DiscussQuestionNode()


@dataclass
class DiscussQuestionNode(Step[QuestionState, Deps, WorkResult]):
    name = "Discuss the Question"
    checkpoint = False

    async def act(self, state: QuestionState, deps: Deps) -> str:
        context = await QuestionContext.read(deps.github, deps.config, state.read_ticket)
        state.experiments.resume_from(context)
        status = QuestionStatus(deps.github, deps.config, deps.reporter)
        async with status.during_conversation(context):
            try:
                await deps.converse(
                    f"Talk through Question #{state.number} with the developer.",
                    context=context.model_dump_json(),
                )
            finally:
                await state.experiments.close()
        return "The developer ended the conversation."

    async def run(self, ctx: GraphRunContext[QuestionState, Deps]) -> End[WorkResult]:
        await self.execute(ctx)
        return End(WorkResult(repository=ctx.deps.github.slug, ticket=ctx.state.read_ticket))


class QuestionFlow(Flow[WorkConfig, QuestionState, WorkResult]):
    name = "question"
    config_type = WorkConfig
    state_type = QuestionState
    result_type = WorkResult
    start = OpenQuestionNode

    def configure_run(self, run: Run, state: QuestionState) -> None:
        tickets = QuestionTicketTools(self.github, state)
        save = ConversationSave()
        lock = Lock()
        # An error can arrive after a write took effect. Only the developer can retry it.
        write_github = Github(self.github.config, self.github.repository, auto_retry=False)
        state.experiments = QuestionExperiments(
            write_github,
            state.number,
            run.reporter,
            run.queue_conversation_reference,
            state.experiment_directory,
        )
        run.experiments = state.experiments
        status = QuestionStatus(write_github, self.config, run.reporter)
        m_tickets = QuestionMTicketTools(write_github, state, self.config, lock, status)
        affected = AffectedMTicketTools(write_github, state, self.config, lock, m_tickets)
        notes = QuestionNoteTools(write_github, state.number, lock)
        ideas = QuestionIdeaTools(self.github, state, save, lock, affected)

        async def record(question: str, answer: str) -> None:
            await ideas.record_answer(run.reporter, question, answer)

        run.flow_conversation_agent = QuestionConversationAgent(
            record=record, save=save, before_end=state.experiments.confirm_end
        )
        run.conversation_tools = lambda reporter: (
            *tickets.tools(reporter),
            *ideas.tools(reporter),
            *m_tickets.tools(reporter),
            *affected.tools(reporter),
            *notes.tools(reporter),
            *state.experiments.tools(reporter),
        )

    async def run(self, number: int, reporter: Reporter) -> WorkResult:
        self.current_run = None
        self._require_screen(number, reporter)
        lock = TicketLock(self.github.slug, number)
        with lock.reserve() as previous:
            if previous is not None:
                answer = await reporter.ask(
                    Ask(
                        text=f"Question #{number} was locked by run {previous.run_id}, which is "
                        "no longer running. Take over the ticket lock?"
                    )
                )
                if answer.value != "yes" or answer.other:
                    raise FlowStopped(f"Question #{number} is still locked by the previous run.")

            ticket = await self.github.issue.get(number)
            if ticket.issue_type != "Question":
                raise FlowError(f"#{number} is no longer a Question.")
            if ticket.state == "closed":
                answer = await reporter.ask(Ask(text=f"Question #{number} is closed. Reopen it?"))
                if answer.value != "yes" or answer.other:
                    raise FlowStopped(f"Question #{number} remains closed.")

            run_id = self._new_run_id()
            with lock.hold(run_id), ExperimentFolders(lock.directory).open() as directory:
                await reporter.report(
                    OutlineChanged(
                        steps=tuple(PlannedStep(name=s.name, parts=s.parts) for s in self.steps())
                    )
                )
                return await self.execute(
                    QuestionState(number=number, ticket=ticket, experiment_directory=directory),
                    reporter,
                    f"#{number}",
                    run_id=run_id,
                )

    def _require_screen(self, number: int, reporter: Reporter) -> None:
        flags = [
            flag
            for enabled, flag in (
                (self.config.auto, "--auto"),
                (self.config.headless, "--headless"),
                (self.config.quiet, "--quiet"),
            )
            if enabled
        ]
        if flags:
            raise FlowError(f"Question #{number} cannot run with {', '.join(flags)} enabled.")
        if not reporter.has_screen:
            raise FlowError(f"Question #{number} requires a terminal with the full screen.")
