"""What an agent SDK has to provide. Fugue knows only this; each SDK has an adapter."""

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import ClassVar

from fugue.core.agents.job import Job

type Output = Callable[[str], Awaitable[None]]
"""Called with the text an agent writes as it works, so it can be shown while it runs."""


class AgentSession(ABC):
    """A conversation with one agent. The first message starts the work; later ones continue it
    in the same session, which is how a wrong answer is sent back to be fixed."""

    @abstractmethod
    async def send(self, message: str) -> str:
        """Say something to the agent and return its complete answer."""

    @abstractmethod
    async def close(self) -> None:
        """End the session and let go of what it holds."""


class AgentAdapter(ABC):
    """Runs jobs on one SDK."""

    name: ClassVar[str]

    @abstractmethod
    async def open(self, job: Job, output: Output) -> AgentSession:
        """Start a session for the job. Nothing is sent yet."""
