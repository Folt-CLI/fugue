"""Turn taking with an agent session, alongside the rest of a run."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Self

from fugue.core.agents.adapter import AgentAdapter, AgentSession, InterruptTimeout, Reply
from fugue.core.agents.job import Job
from fugue.core.reporting import (
    ConversationEnded,
    ConversationInterrupt,
    ConversationMessage,
    ConversationOutput,
    ConversationReply,
    ConversationReporter,
)
from fugue.errors import AgentError


class ConversationThread:
    """Owns a session and delivers messages in turns on a separate task.

    Use the run's reporter to keep thread events in its local record. Call end when the
    thread is no longer needed so the session is closed.
    """

    def __init__(self, name: str, session: AgentSession, reporter: ConversationReporter) -> None:
        self._name = name
        self._session = session
        self._reporter = reporter
        self._waiting: list[str] = []
        self._ready = asyncio.Event()
        self._replying = False
        self._ending = False
        self._interruption: asyncio.Task[None] | None = None
        self._reopen: Callable[[], Awaitable[AgentSession]] | None = None
        self._history: list[dict[str, str | bool | list[str]]] = []
        self._turn_output: list[str] = []
        self._restore_history = False
        self._worker = asyncio.create_task(self._run())

    @classmethod
    async def open(
        cls,
        adapter: AgentAdapter,
        job: Job,
        reporter: ConversationReporter,
        *,
        recover: bool = False,
    ) -> Self:
        """Open a session and route its text and tool output to the thread."""
        turn_output: list[str] = []

        async def show(text: str) -> None:
            if recover:
                turn_output.append(text)
            await reporter.report(ConversationOutput(thread=job.name, text=text))

        async def open_session() -> AgentSession:
            return await adapter.open(job, show)

        thread = cls(job.name, await open_session(), reporter)
        if recover:
            thread._reopen = open_session
            thread._turn_output = turn_output
        return thread

    @property
    def ended(self) -> bool:
        return self._worker.done()

    async def send(self, text: str) -> None:
        """Accept a message without waiting for an answer."""
        if self._ending or not text.strip():
            return
        if text.strip() == "/end":
            await self.end()
            return
        self._waiting.append(text)
        self._ready.set()
        await self._reporter.report(ConversationMessage(thread=self._name, text=text))

    async def interrupt(self) -> None:
        """Request an interrupt once for the current reply, if there is one."""
        if self._replying and self._interruption is None:
            self._interruption = asyncio.create_task(self._interrupt())
            await asyncio.shield(self._interruption)

    async def end(self) -> None:
        """End the thread, keeping any interrupted reply and discarding waiting messages."""
        self._ending = True
        self._waiting.clear()
        self._ready.set()
        await self.interrupt()
        await asyncio.shield(self._worker)

    async def _run(self) -> None:
        error = ""
        messages: list[str] = []
        try:
            while not self._ending:
                if not messages:
                    await self._ready.wait()
                    if self._ending:
                        break
                    messages = [self._waiting.pop(0)]
                await self._turn(messages)
                messages, self._waiting = self._waiting, []
                self._ready.clear()
        except Exception as failure:
            error = str(failure)
        finally:
            self._ending = True
            self._waiting.clear()
            try:
                await self._session.close()
            except Exception as failure:
                error = error or str(failure)
            await self._reporter.report(ConversationEnded(thread=self._name, error=error))

    async def _turn(self, messages: list[str]) -> None:
        message = "\n\n".join(messages)
        if self._restore_history:
            history = json.dumps(self._history, ensure_ascii=False)
            message = (
                "Your last reply was interrupted by the developer. The session has been replaced. "
                "Use this conversation history as context.\n\n"
                f"{history}\n\nNew developer messages:\n{message}"
            )
            self._restore_history = False
        timed_out = False
        try:
            reply = await self._reply(message)
        except InterruptTimeout as failure:
            if self._reopen is None:
                raise
            timed_out = True
            reply = Reply(text=failure.partial, interrupted=True)
        if self._reopen is not None:
            self._history.append(
                {
                    "messages": messages,
                    "output": self._turn_output.copy(),
                    "reply": reply.text,
                    "interrupted": reply.interrupted,
                }
            )
            self._turn_output.clear()
        await self._reporter.report(
            ConversationReply(thread=self._name, text=reply.text, interrupted=reply.interrupted)
        )
        if timed_out and not self._ending and self._reopen is not None:
            self._session = await self._reopen()
            self._restore_history = True

    async def _reply(self, message: str) -> Reply:
        self._replying = True
        try:
            return await self._session.send(message)
        finally:
            self._replying = False
            if self._interruption is not None:
                # A late interrupt belongs to this turn even if the answer just arrived.
                await self._interruption
                self._interruption = None

    async def _interrupt(self) -> None:
        with suppress(AgentError):  # The same failure comes back through send.
            await self._session.interrupt()
        await self._reporter.report(ConversationInterrupt(thread=self._name))
