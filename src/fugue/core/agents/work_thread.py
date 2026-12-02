"""A conversation thread attached to a work agent's job."""

import asyncio

from fugue.core.agents.adapter import AgentSession
from fugue.core.agents.job import Job
from fugue.core.reporting import (
    ConversationEnded,
    ConversationMessage,
    ConversationOutput,
    ConversationReply,
    Output,
    Reporter,
)
from fugue.errors import AgentError


class WorkAgentThread:
    """Queue messages for the job runner, which owns the session and drives every turn."""

    def __init__(self, job: Job, reporter: Reporter) -> None:
        self._job = job
        self._reporter = reporter
        self._waiting: list[str] = []
        self._connected = False
        self._ended = False

    @property
    def ended(self) -> bool:
        return self._ended

    def connect(self) -> bool:
        """Open the thread for input while the job can still take a turn."""
        if self._ended:
            return False
        self._connected = True
        return True

    async def send(self, text: str) -> None:
        """Accept a message for delivery after the current turn."""
        if self._connected and not self._ended and text.strip():
            self._waiting.append(text)
            await self._reporter.report(ConversationMessage(thread=self._job.name, text=text))

    async def show(self, text: str) -> None:
        """Report the adapter's visible output to the AI page and the connected thread."""
        await self._reporter.report(Output(stream="ai", text=text, agent=self._job.name))
        if self._connected:
            await self._reporter.report(ConversationOutput(thread=self._job.name, text=text))

    async def answer(self, session: AgentSession, prompt: str) -> str:
        """Get a full answer after every queued message has received a reply."""
        answer = await self._reply(session, prompt)
        while self._waiting:
            while self._waiting:
                messages, self._waiting = self._waiting, []
                await self._reply(
                    session,
                    "The developer sent these messages while you were working. "
                    "Reply to them now. The full answer for the job will be requested separately."
                    "\n\n" + "\n\n".join(messages),
                )
            answer = await self._reply(
                session,
                "Carry on with the job, taking the developer's messages into account. "
                "Send the whole answer in the requested format.",
            )
        return answer

    async def _reply(self, session: AgentSession, message: str) -> str:
        try:
            reply = await asyncio.wait_for(session.send(message), self._job.timeout)
        except TimeoutError:
            raise AgentError(
                f"the {self._job.name} agent did not answer in {self._job.timeout:.0f} seconds"
            ) from None
        if self._connected:
            await self._reporter.report(
                ConversationReply(
                    thread=self._job.name, text=reply.text, interrupted=reply.interrupted
                )
            )
        if reply.interrupted:
            raise AgentError(f"the {self._job.name} agent's reply was interrupted")
        return reply.text

    def stop(self) -> None:
        """Stop accepting messages before the runner closes the session."""
        self._ended = True
        self._waiting.clear()

    async def report_ended(self, error: str) -> None:
        if self._connected:
            await self._reporter.report(ConversationEnded(thread=self._job.name, error=error))
