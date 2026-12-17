"""What a flow tells the world about, as data. Core says what happened; an interface decides
how to show it. Each event carries a `kind`, so it can be sent as JSON and read back."""

from enum import StrEnum
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict

from fugue.core.reporting.questions import Answer, Ask, Chat, Form, Select
from fugue.models import FieldChange, PullRequest, Ticket


class RunState(StrEnum):
    """The three states a run is in. It is Running, or Stopped, or Finished, and nothing else.

    A run only becomes Finished by finishing, or by being finished from outside on purpose. Any
    other end of work is a Stop, which can be continued: that is the point of the state."""

    RUNNING = "running"
    STOPPED = "stopped"
    FINISHED = "finished"


class StopReason(StrEnum):
    """Why a run stopped. There will be more ways than these."""

    DECLINED = "declined"  # the person said no to going on
    FAILED = "failed"  # a step raised an error
    SCREEN_CLOSED = "screen_closed"


class Event(BaseModel):
    """Something that happened. `run_id` and `flow` say which run it belongs to; the flow's
    reporter fills them in, so a step never has to know them."""

    model_config = ConfigDict(frozen=True)

    state: ClassVar[RunState | None] = (
        None  # the state a run is in after this event, if it sets one
    )

    run_id: str = ""
    flow: str = ""


class PlannedStep(BaseModel):
    """A step in the list of what a run will do: its name and the parts it is made of."""

    model_config = ConfigDict(frozen=True)

    name: str
    parts: tuple[str, ...] = ()


class OutlineChanged(Event):
    """The steps the run will go through are now these. Sent when the ticket's Size is known, and
    again if analysis promotes the ticket, so a checklist always shows what is really ahead;
    steps that already ran keep their state."""

    kind: Literal["outline_changed"] = "outline_changed"
    steps: tuple[PlannedStep, ...]


class StepStarted(Event):
    kind: Literal["step_started"] = "step_started"
    step: str


class StepFinished(Event):
    kind: Literal["step_finished"] = "step_finished"
    step: str
    detail: str = ""


class PartStarted(Event):
    """A part of a step began: a custom command, for example. A step names its parts up front
    (`Step.parts`), so an interface can list them before they run."""

    kind: Literal["part_started"] = "part_started"
    step: str = ""  # filled in with the running step when left out
    part: str


class PartFinished(Event):
    kind: Literal["part_finished"] = "part_finished"
    step: str = ""
    part: str
    ok: bool = True
    detail: str = ""


class StepFailed(Event):
    kind: Literal["step_failed"] = "step_failed"
    step: str
    message: str


class Message(Event):
    kind: Literal["message"] = "message"
    text: str
    level: Literal["info", "warning"] = "info"


class Output(Event):
    """A line a process or an agent wrote. `stdout` and `stderr` are what the commands a flow
    runs print (git, custom commands). `ai` is what an agent says as it works, and `agent`
    identifies the agent, since several can run at once."""

    kind: Literal["output"] = "output"
    stream: Literal["stdout", "stderr", "ai"]
    text: str
    agent: str = ""


class AgentStarted(Event):
    """An agent session began. `agent` is its name, unique within the run (`implementer`,
    `reviewer 2`); `role` says what it is for."""

    kind: Literal["agent_started"] = "agent_started"
    agent: str
    role: str = ""


class AgentFinished(Event):
    kind: Literal["agent_finished"] = "agent_finished"
    agent: str
    failed: bool = False


class UsageReported(Event):
    """Measured token counts reported by an agent turn (never estimated dollar costs)."""

    kind: Literal["usage_reported"] = "usage_reported"
    agent: str
    step: str = ""
    tokens_in: int = 0
    tokens_out: int = 0


class AgentHoldChanged(Event):
    """A work agent's step is held or has been handed back."""

    kind: Literal["agent_hold_changed"] = "agent_hold_changed"
    agent: str
    held: bool


class ConversationEvent(Event):
    """Something that happened in a named conversation thread in the run."""

    thread: str


class ConversationOpened(ConversationEvent):
    """A flow opened the thread to talk through a purpose."""

    kind: Literal["conversation_opened"] = "conversation_opened"
    purpose: str


class ConversationMessage(ConversationEvent):
    """A developer message accepted by the thread, including one waiting for its turn."""

    kind: Literal["conversation_message"] = "conversation_message"
    text: str


class ConversationMessagesDelivered(ConversationEvent):
    """The oldest waiting developer messages are going into the next turn."""

    kind: Literal["conversation_messages_delivered"] = "conversation_messages_delivered"
    count: int


class ToolAction(BaseModel):
    """One use of a tool by an agent: what it was asked and what it returned."""

    model_config = ConfigDict(frozen=True)

    TITLE_LIMIT: ClassVar[int] = 100
    TEXT_LIMIT: ClassVar[int] = 4000
    """The most characters kept of what a tool was asked, and of what it returned."""

    title: str
    input: str
    result: str | None = None  # None: the turn ended without a result

    @classmethod
    def of(cls, title: str, input: str, result: str | None = None) -> "ToolAction":
        """A tool action with a one-line title and long texts cut."""
        line = " ".join(title.split())
        if len(line) > cls.TITLE_LIMIT:
            line = line[: cls.TITLE_LIMIT - 3] + "..."
        return cls(
            title=line,
            input=cls._cut(input),
            result=None if result is None else cls._cut(result),
        )

    @classmethod
    def _cut(cls, text: str) -> str:
        left_out = len(text) - cls.TEXT_LIMIT
        if left_out <= 0:
            return text
        return f"{text[: cls.TEXT_LIMIT]}\n[Cut: {left_out} more characters left out]"


class ConversationOutput(ConversationEvent):
    """Output as the session reports it, including descriptions of tool actions."""

    kind: Literal["conversation_output"] = "conversation_output"
    text: str
    tool: ToolAction | None = None
    """Set for a tool action; `text` is then its one-line description."""
    notice: bool = False
    """Fugue's own account of something done in the thread, not words of the agent."""


class ConversationQuestion(ConversationEvent):
    """A question waiting for an answer in this thread."""

    kind: Literal["conversation_question"] = "conversation_question"
    question_id: str
    question: Ask | Select | Chat | Form


class ConversationAnswer(ConversationEvent):
    """The answer to a thread question. None means it was withdrawn unanswered."""

    kind: Literal["conversation_answer"] = "conversation_answer"
    question_id: str
    answer: Answer | None


class ConversationReply(ConversationEvent):
    """The session's answer for the turn, including any text kept after an interruption."""

    kind: Literal["conversation_reply"] = "conversation_reply"
    text: str
    interrupted: bool = False


class ConversationInterrupt(ConversationEvent):
    kind: Literal["conversation_interrupt"] = "conversation_interrupt"


class ConversationEnded(ConversationEvent):
    kind: Literal["conversation_ended"] = "conversation_ended"
    error: str = ""


class ConversationWorktreeChanged(ConversationEvent):
    """A file edit or commit made through the conversation."""

    kind: Literal["conversation_worktree_changed"] = "conversation_worktree_changed"
    action: Literal["written", "deleted", "committed"]
    files: tuple[str, ...]
    uncommitted: tuple[str, ...]
    commit: str | None = None


class TicketRead(Event):
    kind: Literal["ticket_read"] = "ticket_read"
    repository: str
    ticket: Ticket


class TicketDetails(Event):
    """What the project knows about the ticket: its status, size, type, priority and the other
    fields, in the order they are worth reading."""

    kind: Literal["ticket_details"] = "ticket_details"
    repository: str
    number: int
    fields: dict[str, str]


class StatusMoved(Event):
    kind: Literal["status_moved"] = "status_moved"
    repository: str
    change: FieldChange


class WorktreeReady(Event):
    kind: Literal["worktree_ready"] = "worktree_ready"
    path: str
    branch: str
    base: str
    new_branch: bool
    reused: bool


class PullRequestReady(Event):
    """The run found or opened its pull request."""

    kind: Literal["pull_request_ready"] = "pull_request_ready"
    pull: PullRequest


class RunStarted(Event):
    state: ClassVar[RunState | None] = RunState.RUNNING

    kind: Literal["run_started"] = "run_started"
    subject: str


class RunResumed(Event):
    """A stopped run goes on."""

    state: ClassVar[RunState | None] = RunState.RUNNING

    kind: Literal["run_resumed"] = "run_resumed"
    step: str = ""


class RunStopped(Event):
    """The run stopped, for the `reason`. For a declined stop the run waits, and the question the
    person said no to comes back when they ask for it."""

    state: ClassVar[RunState | None] = RunState.STOPPED

    kind: Literal["run_stopped"] = "run_stopped"
    reason: StopReason
    message: str
    step: str = ""


class RunFinished(Event):
    state: ClassVar[RunState | None] = RunState.FINISHED

    kind: Literal["run_finished"] = "run_finished"


class Answered(Event):
    kind: Literal["answered"] = "answered"
    question: str
    answer: str
    other: bool = False
    auto: bool = False
