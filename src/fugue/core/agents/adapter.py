"""What an agent SDK has to provide. Fugue knows only this; each SDK has an adapter."""

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import ClassVar, Protocol

from pydantic import BaseModel, ConfigDict

from fugue.core.agents.job import Job
from fugue.core.reporting import ToolAction
from fugue.errors import AgentError


class Output(Protocol):
    """Called with what an agent writes and does as it works, so it can be shown while it runs.

    Text alone is something the agent wrote. A tool is described in one line of text: on the AI
    page (`on_page`) as soon as the adapter has a line to show, and in the thread (`in_thread`)
    with its `tool` action, once it has returned or the turn has ended without a result.
    """

    async def __call__(
        self,
        text: str,
        tool: ToolAction | None = None,
        *,
        on_page: bool = True,
        in_thread: bool = True,
    ) -> None: ...


class Reply(BaseModel):
    """Text received in one turn, including any partial text from an interruption."""

    model_config = ConfigDict(frozen=True)

    text: str
    interrupted: bool = False
    tokens_in: int = 0
    tokens_out: int = 0


class InterruptTimeout(AgentError):
    """The reply could not be stopped and the session had to close."""

    def __init__(self, reason: str, partial: str) -> None:
        super().__init__(reason)
        self.partial = partial


class PendingReply:
    """Lets a session request an interrupt once the adapter has started the turn."""

    def __init__(self) -> None:
        self.ready = asyncio.Event()
        self.interrupt: Callable[[], Awaitable[object]] | None = None
        self.partial: Callable[[], str] = lambda: ""
        self.failure: AgentError | None = None

    def started(self, interrupt: Callable[[], Awaitable[object]]) -> None:
        self.interrupt = interrupt
        self.ready.set()


class AgentSession(ABC):
    """A conversation with one agent. The first message starts the work; later ones continue it
    in the same session, which is how a wrong answer is sent back to be fixed."""

    INTERRUPT_TIMEOUT = 5.0
    INTERRUPTED_NOTICE = "Your last reply was interrupted by the developer.\n\n"
    READ_ONLY_NOTICE = (
        "Your job is finished. Answer the developer using its history and read-only access. "
        "Do not make changes to files, plans or reviews.\n\n"
    )

    def __init__(self) -> None:
        self._active: tuple[PendingReply, asyncio.Task[Reply]] | None = None
        self._interruption: asyncio.Task[None] | None = None
        self._interrupted = False
        self._closed = False
        self._read_only = False

    def make_read_only(self) -> None:
        """Allow only read-only turns from now on."""
        self._read_only = True

    async def send(self, message: str) -> Reply:
        """Send one message and return its reply. Use a separate task to interrupt it."""
        if self._interruption is not None:
            await asyncio.shield(self._interruption)
        if self._closed:
            raise AgentError("the agent session is closed")
        if self._active is not None:
            raise AgentError("the agent session already has a reply in progress")
        pending = PendingReply()
        if self._interrupted:
            message = self.INTERRUPTED_NOTICE + message
        if self._read_only:
            turn = self._send_read_only(self.READ_ONLY_NOTICE + message, pending)
        else:
            turn = self._send(message, pending)
        task = asyncio.create_task(turn)
        self._active = pending, task
        try:
            reply = await task
            if pending.failure is not None:
                raise pending.failure
            self._interrupted = reply.interrupted
            return reply
        except asyncio.CancelledError:
            if pending.failure is not None:
                raise pending.failure from None
            raise
        finally:
            self._active = None
            pending.ready.set()

    async def interrupt(self) -> None:
        """Stop the active reply. Its send returns the partial reply or raises AgentError."""
        if self._active is None or self._interruption is not None:
            return
        pending, task = self._active
        if not task.done():
            self._interruption = asyncio.create_task(self._interrupt(pending, task))
            await asyncio.shield(self._interruption)

    async def _interrupt(self, pending: PendingReply, task: asyncio.Task[Reply]) -> None:
        request_error: Exception | None = None
        try:
            async with asyncio.timeout(self.INTERRUPT_TIMEOUT):
                await pending.ready.wait()
                if task.done():
                    return
                assert pending.interrupt is not None
                try:
                    await pending.interrupt()
                except Exception as error:
                    # The request can lose a race with a turn that already finished.
                    request_error = error
                await asyncio.wait({task})
        except TimeoutError:
            if not task.done():
                reason = "the agent did not stop in time after interruption"
                if request_error is not None:
                    reason += f": {request_error}"
                await self._interrupt_failed(
                    pending, task, InterruptTimeout(reason, pending.partial())
                )
        finally:
            self._interruption = None

    async def _interrupt_failed(
        self, pending: PendingReply, task: asyncio.Task[Reply], error: AgentError
    ) -> None:
        pending.failure = error
        task.cancel()
        try:
            await self.close()
        except Exception as close_error:
            raise error from close_error
        raise error

    async def close(self) -> None:
        """End the session and let go of what it holds."""
        if not self._closed:
            self._closed = True
            await self._close()

    @abstractmethod
    async def _send(self, message: str, pending: PendingReply) -> Reply:
        """Run a turn and register its interrupt request as soon as it starts."""

    async def _send_read_only(self, message: str, pending: PendingReply) -> Reply:
        """Run a turn with reduced access, when the adapter can enforce it."""
        raise AgentError("this agent session does not support read-only follow-up")

    @abstractmethod
    async def _close(self) -> None:
        """Close the adapter's connection."""


class AgentAdapter(ABC):
    """Runs jobs on one SDK."""

    name: ClassVar[str]

    @abstractmethod
    async def open(self, job: Job, output: Output) -> AgentSession:
        """Start a session for the job. Nothing is sent yet."""
