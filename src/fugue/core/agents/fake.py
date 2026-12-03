"""A stand-in for an agent SDK that calls no model: it answers from a script.

It is for testing: the runner, the template retry and the flows can be tried without a login,
a cost or a wait. It is never chosen by a setting.
"""

import asyncio
from collections.abc import Callable, Sequence

from fugue.core.agents.adapter import AgentAdapter, AgentSession, Output, PendingReply, Reply
from fugue.core.agents.job import Access, Job

type Script = Callable[[Job, int, str], str]
"""Given the job, how many messages the session has had (from 0) and the message, returns the
answer."""


class FakeSession(AgentSession):
    def __init__(self, job: Job, script: Script, output: Output) -> None:
        super().__init__()
        self.job = job
        self.sent: list[str] = []
        self.closed = False
        self._script = script
        self._output = output

    async def _send(self, message: str, pending: PendingReply) -> Reply:
        answer = self._script(self.job, len(self.sent), message)
        self.sent.append(message)
        text = ""

        async def show() -> None:
            nonlocal text
            text = answer
            await self._output(answer)

        output = asyncio.create_task(show())
        interrupted = False

        async def interrupt() -> None:
            nonlocal interrupted
            interrupted = output.cancel()

        pending.started(interrupt)
        try:
            await output
        except asyncio.CancelledError:
            if not interrupted:
                raise
        return Reply(text=text, interrupted=interrupted)

    async def _close(self) -> None:
        self.closed = True

    async def _send_read_only(self, message: str, pending: PendingReply) -> Reply:
        self.job = self.job.for_read_only_talk(Access.READ_ONLY)
        return await self._send(message, pending)


class FakeAdapter(AgentAdapter):
    """Answers with `answers` in order, one for each message (the last is repeated when they run
    out), or with whatever a `Script` returns.

        adapter = FakeAdapter(["## Wrong", "## Right\\n\\ntext"])
        adapter.sessions        # every session opened, with what was sent to it
    """

    name = "fake"

    def __init__(self, answers: Sequence[str] | Script) -> None:
        self.sessions: list[FakeSession] = []
        if callable(answers):
            self._script: Script = answers
        else:
            replies = list(answers)
            self._script = lambda job, count, message: replies[min(count, len(replies) - 1)]

    async def open(self, job: Job, output: Output) -> FakeSession:
        session = FakeSession(job, self._script, output)
        self.sessions.append(session)
        return session
