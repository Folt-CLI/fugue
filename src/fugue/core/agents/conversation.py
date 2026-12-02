"""Turn taking with an agent session, alongside the rest of a run."""

import asyncio
from contextlib import suppress
from typing import Self

from fugue.core.agents.adapter import AgentAdapter, AgentSession, Reply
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
        self._worker = asyncio.create_task(self._run())

    @classmethod
    async def open(cls, adapter: AgentAdapter, job: Job, reporter: ConversationReporter) -> Self:
        """Open a session and route its text and tool output to the thread."""

        async def show(text: str) -> None:
            await reporter.report(ConversationOutput(thread=job.name, text=text))

        session = await adapter.open(job, show)
        return cls(job.name, session, reporter)

    async def send(self, text: str) -> None:
        """Accept a message without waiting for an answer."""
        if self._ending or not text.strip():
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
                reply = await self._reply("\n\n".join(messages))
                await self._reporter.report(
                    ConversationReply(
                        thread=self._name, text=reply.text, interrupted=reply.interrupted
                    )
                )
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
