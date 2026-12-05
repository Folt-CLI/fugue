"""How a flow talks to whoever runs it."""

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Protocol

from fugue.core.reporting.events import (
    ConversationEvent,
    ConversationQuestion,
    ConversationReply,
    Event,
)
from fugue.core.reporting.questions import Answer, Question
from fugue.errors import FlowStopped

if TYPE_CHECKING:
    from fugue.core.agents.work_thread import WorkAgentThread


class ConversationReporter(Protocol):
    """Receives thread events, including questions and their resolution.

    A run uses its RunReporter to record and forward them. The thread receives input separately.
    """

    async def report(self, event: ConversationEvent) -> None:
        """Record and show an event without waiting for input."""


class Reporter(ABC):
    """An interface implements this to show events and answer questions.

    Core calls it and never prints or prompts itself. The command line shows events with
    Rich; a server could forward them as JSON; a script can use `SilentReporter`.
    """

    can_hold: bool = False
    """Whether the interface can leave a question waiting and bring it back later. A terminal
    prompt cannot, so a run that is declined there ends and is run again to continue."""

    has_screen: bool = False
    """Whether the interface displays the full terminal screen."""

    work_agents: dict[str, "WorkAgentThread"] | None = None
    """The work agents available to connect to, when attached to a run."""

    keep_work_sessions: bool = False
    """Whether the interface can keep finished work sessions and close them on exit."""

    conversation_input_is_direct: bool = False
    """Whether the interface sends input through the thread's own controls."""

    @property
    def can_converse(self) -> bool:
        """Whether a developer is available to talk to a flow."""
        return False

    async def read_conversation(self, event: ConversationQuestion | ConversationReply) -> str:
        """Show the agent's turn and read text. An unavailable answer stops the flow."""
        raise FlowStopped("Stopped: no answer was given.")

    @abstractmethod
    async def report(self, event: Event) -> None:
        """Something happened."""

    @abstractmethod
    async def ask(self, question: Question) -> Answer:
        """Stop and ask. Returns the answer."""


class SilentReporter(Reporter):
    """Shows nothing and answers every question with its default answer."""

    async def report(self, event: Event) -> None:
        return None

    async def ask(self, question: Question) -> Answer:
        return question.default_answer()
