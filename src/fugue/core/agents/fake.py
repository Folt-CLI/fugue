"""A stand-in for an agent SDK that calls no model: it answers from a script.

It is for testing: the runner, the template retry and the flows can be tried without a login,
a cost or a wait. It is never chosen by a setting.
"""

from collections.abc import Callable, Sequence

from fugue.core.agents.adapter import AgentAdapter, AgentSession, Output
from fugue.core.agents.job import Job

type Script = Callable[[Job, int, str], str]
"""Given the job, how many messages the session has had (from 0) and the message, returns the
answer."""


class FakeSession(AgentSession):
    def __init__(self, job: Job, script: Script, output: Output) -> None:
        self.job = job
        self.sent: list[str] = []
        self.closed = False
        self._script = script
        self._output = output

    async def send(self, message: str) -> str:
        answer = self._script(self.job, len(self.sent), message)
        self.sent.append(message)
        await self._output(answer)
        return answer

    async def close(self) -> None:
        self.closed = True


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
