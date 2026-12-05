"""The live view of one run and its conversation agent."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fugue.core.agents.conversation import ConversationThread
from fugue.core.agents.conversation_agent import ConversationAgent
from fugue.core.agents.conversation_worktree import ConversationWorktree
from fugue.core.agents.tools import QuestionReporter, Tool
from fugue.core.agents.work_thread import WorkAgentThread
from fugue.core.flow.records import RunReporter
from fugue.core.flow.state import TicketState
from fugue.core.github import Github
from fugue.core.reporting import (
    AgentFinished,
    AgentStarted,
    ConversationOutput,
    ConversationReply,
    Event,
    OutlineChanged,
    Output,
    PullRequestReady,
    Reporter,
    RunResumed,
    RunState,
    RunStopped,
    StepFailed,
    StepFinished,
    StepStarted,
    StopReason,
    TicketRead,
    WorktreeReady,
)
from fugue.errors import FlowError, FlowStopped, FugueError
from fugue.models import PullRequest, Ticket

if TYPE_CHECKING:
    from fugue.core.work.question.experiments import QuestionExperiments
    from fugue.core.work.unit.commit import CommitMessage


class RunActivity(BaseModel):
    """A snapshot of the run as its steps and agents report their progress."""

    model_config = ConfigDict(frozen=True)

    state: RunState
    stop_reason: StopReason | None
    step: str | None
    step_running: bool
    position: int | None
    total_steps: int
    active_agents: tuple[str, ...]
    held_agents: tuple[str, ...] = ()
    agents_with_logs: tuple[str, ...]
    repository: Path
    worktree: Path | None
    pull_request: int | None = None
    conversation_commit_prefix: str | None = None
    conversation_worktree_held: bool = False
    conversation_uncommitted: tuple[str, ...] = ()


class AgentLogInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: str = Field(description="The agent name as listed by read_run.")
    offset: int = Field(default=0, ge=0, description="How many entries to skip.")
    limit: int = Field(default=100, gt=0, description="Maximum number of entries to return.")


class Run:
    """Keeps activity and visible agent output in memory whether or not the run is recorded."""

    def __init__(
        self,
        github: Github,
        reporter: Reporter,
        *,
        run_id: str,
        flow: str,
        record: Path | None,
        auto: bool,
        steps: tuple[str, ...],
        ticket_state: TicketState | None = None,
    ) -> None:
        self._github = github
        self._ticket_state = ticket_state
        self._ticket: Ticket | None = None
        self._state = RunState.RUNNING
        self._stop_reason: StopReason | None = None
        self._steps = steps
        self._step: str | None = None
        self._step_running = False
        self.executing = True
        self._worktree: Path | None = None
        self._pull: PullRequest | None = None
        self._active_agents: dict[str, None] = {}
        self._logs: dict[str, list[str]] = {}
        self._conversation: ConversationThread | None = None
        self._conversation_lock = asyncio.Lock()
        self._conversations_closed = False
        self._flow_conversation = False
        self.flow_conversation_agent: ConversationAgent | None = None
        self.conversation_tools: Callable[[QuestionReporter], tuple[Tool, ...]] | None = None
        self.experiments: QuestionExperiments | None = None
        self.reporter = RunReporter(
            reporter, run_id=run_id, flow=flow, record=record, auto=auto, observe=self._observe
        )
        self._conversation_worktree = ConversationWorktree(self.reporter, ConversationAgent.name)

    @property
    def activity(self) -> RunActivity:
        position = next((i for i, name in enumerate(self._steps, 1) if name == self._step), None)
        return RunActivity(
            state=self._state,
            stop_reason=self._stop_reason,
            step=self._step,
            step_running=self._step_running,
            position=position,
            total_steps=len(self._steps),
            active_agents=tuple(self._active_agents),
            held_agents=tuple(
                name for name, thread in self.reporter.work_agents.items() if thread.held
            ),
            agents_with_logs=tuple(self._logs),
            repository=self._github.repository.root,
            worktree=self._worktree,
            pull_request=self._pull.number if self._pull is not None else None,
            conversation_commit_prefix=self._conversation_worktree.commit_prefix,
            conversation_worktree_held=self._conversation_worktree.held and not self._step_running,
            conversation_uncommitted=self._conversation_worktree.files,
        )

    def agent_log(self, agent: str) -> tuple[str, ...]:
        """The agent's visible text and tool calls in the order they were reported."""
        return tuple(self._logs.get(agent, ()))

    @property
    def read_only(self) -> bool:
        return (
            self._conversations_closed
            or not self.executing
            or self._state is RunState.FINISHED
            or self._stop_reason is StopReason.FAILED
        )

    def connect_work_agent(self, agent: str) -> WorkAgentThread | None:
        """Return the work agent's thread, opening it to input on first connection."""
        if self._conversations_closed:
            return None
        thread = self.reporter.work_agents.get(agent)
        return thread if thread is not None and thread.connect() else None

    async def close_screen(self, execution: asyncio.Task[None]) -> str | None:
        """Stop the run before closing the sessions it kept for the screen."""
        self._conversations_closed = True
        self.reporter.keep_work_sessions = False
        activity = self.activity
        message = None
        if not execution.done() and activity.state is RunState.RUNNING:
            if activity.held_agents:
                message = "Stopped while holding work agents: " + ", ".join(activity.held_agents)
            elif activity.conversation_worktree_held:
                message = "Stopped while the conversation held the worktree."
            else:
                message = "Stopped because the screen closed."
        execution.cancel()
        try:
            await asyncio.gather(execution, return_exceptions=True)
            if message is not None:
                await self.reporter.report(
                    RunStopped(reason=StopReason.SCREEN_CLOSED, message=message)
                )
        finally:
            await self.close_conversations()
        return message

    async def close_conversations(self) -> None:
        """Release the sessions owned by the screen."""
        self._conversations_closed = True
        self.reporter.keep_work_sessions = False
        try:
            await self.stop_conversation_writes()
        finally:
            async with self._conversation_lock:
                close = [thread.close() for thread in self.reporter.work_agents.values()]
                if self._conversation is not None:
                    close.append(self._conversation.end())
                for result in await asyncio.gather(*close, return_exceptions=True):
                    if isinstance(result, BaseException):
                        raise result

    async def open_conversation(self, agent: ConversationAgent | None = None) -> ConversationThread:
        """Open the run's conversation thread, or return the one already open."""
        async with self._conversation_lock:
            if self._conversations_closed:
                raise FlowStopped("The screen has closed.")
            if self.flow_conversation_agent is not None:
                if self._conversation is not None and self._conversation.ended:
                    raise FlowStopped("The conversation ended.")
                if not self._flow_conversation:
                    raise FlowStopped("The conversation opens after the ticket is read.")
            if self._conversation is None or self._conversation.ended:
                self._conversation = await (
                    self.flow_conversation_agent or agent or ConversationAgent()
                ).open(
                    self._worktree or self._github.repository.root,
                    self._tools() if self.flow_conversation_agent is None else (),
                    self.reporter,
                    flow_owns_conversation=lambda: self._flow_conversation,
                    run_is_read_only=lambda: self.read_only,
                    github=self._github,
                    current_pull=lambda: self._pull,
                    flow_tools=self.conversation_tools,
                )
            return self._conversation

    async def converse(
        self, purpose: str, *, agent: ConversationAgent | None = None, context: str = ""
    ) -> None:
        """Open the run's conversation agent for a flow and wait for the developer to end it."""
        if not self.reporter.can_converse or self.read_only:
            raise FlowStopped("Stopped: no answer was given.")
        if self._flow_conversation:
            raise FlowError("The run already has a flow conversation.")
        self._flow_conversation = True
        try:
            thread = await self.open_conversation(agent)
            read = (
                None
                if self.reporter.conversation_input_is_direct
                else self.reporter.read_conversation
            )
            await thread.converse(purpose, read, context=context)
        finally:
            self._flow_conversation = False

    def queue_conversation_reference(self, label: str, content: str) -> None:
        """Supply reference material to the ongoing flow conversation."""
        if self._flow_conversation and self._conversation is not None:
            self._conversation.queue_reference(label, content)

    def prepare_conversation_writes(
        self,
        path: Path,
        message: "CommitMessage",
        *,
        on_commit: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Give the conversation access to the prepared unit's worktree and commit rules."""
        self._conversation_worktree.prepare(path, message, on_commit)

    async def wait_for_conversation_writes(self) -> None:
        await self._conversation_worktree.wait()

    async def stop_conversation_writes(self) -> None:
        await self._conversation_worktree.stop()

    def _observe(self, event: Event) -> None:
        if event.state is not None:
            self._state = event.state
            self._stop_reason = event.reason if isinstance(event, RunStopped) else None
            if self.read_only:
                self._conversation_worktree.close()
        match event:
            case OutlineChanged(steps=steps):
                self._steps = tuple(step.name for step in steps)
            case StepStarted(step=step):
                self._step = step
                self._step_running = True
                self._conversation_worktree.step_started()
            case StepFinished():
                self._step_running = False
                self._conversation_worktree.step_finished()
            case StepFailed():
                self._step_running = False
                self.executing = False
                self._conversation_worktree.close()
            case RunStopped(step=step) | RunResumed(step=step):
                self._step = step or self._step
                self._step_running = False
            case TicketRead(ticket=ticket):
                self._ticket = ticket
            case WorktreeReady(path=path):
                self._worktree = Path(path)
            case PullRequestReady(pull=pull):
                self._pull = pull
            case AgentStarted(agent=agent):
                self._active_agents[agent] = None
                self._logs.setdefault(agent, [])
            case AgentFinished(agent=agent):
                self._active_agents.pop(agent, None)
            case Output(stream="ai", agent=agent, text=text) if agent:
                self._logs.setdefault(agent, []).append(text)
            case ConversationOutput(thread=thread, text=text) if (
                thread not in self.reporter.work_agents
            ):
                self._logs.setdefault(thread, []).append(text)
            case ConversationReply(thread=thread, text=text, interrupted=True) if text:
                self._logs.setdefault(thread, []).append(f"{text}\n[Interrupted]")

    def _tools(self) -> tuple[Tool, ...]:
        no_arguments = {"type": "object", "properties": {}, "additionalProperties": False}
        return (
            Tool(
                "read_run",
                "Read the current activity and paths of the run.",
                no_arguments,
                self._read_run,
                read_only=True,
            ),
            Tool(
                "read_ticket",
                "Read the ticket this run is working on.",
                no_arguments,
                self._read_ticket,
                read_only=True,
            ),
            Tool(
                "read_agent_log",
                "Read visible text and tool calls from an agent in this run.",
                AgentLogInput.model_json_schema(),
                self._read_agent_log,
                read_only=True,
            ),
            *self._conversation_worktree.tools(
                lambda: self._flow_conversation and self._step_running
            ),
        )

    async def _read_run(self, _: dict[str, Any]) -> str:
        return self.activity.model_dump_json()

    async def _read_ticket(self, _: dict[str, Any]) -> str:
        ticket = self._ticket_state.ticket if self._ticket_state else None
        ticket = ticket or self._ticket
        if ticket is None and self._ticket_state is not None:
            try:
                self._ticket = ticket = await self._github.issue.get(self._ticket_state.number)
            except FugueError as error:
                return json.dumps({"error": str(error)})
        if ticket is None:
            return json.dumps({"error": "This run has no ticket."})
        return ticket.model_dump_json()

    async def _read_agent_log(self, args: dict[str, Any]) -> str:
        try:
            query = AgentLogInput.model_validate(args)
        except ValidationError as error:
            return json.dumps({"error": error.errors()[0]["msg"]})
        if query.agent not in self._logs:
            return json.dumps(
                {"error": f"No log for {query.agent!r}. Use read_run for agent names."}
            )
        entries = self._logs[query.agent]
        end = query.offset + query.limit
        return json.dumps(
            {
                "entries": entries[query.offset : end],
                "next_offset": end if end < len(entries) else None,
            },
            ensure_ascii=False,
        )
