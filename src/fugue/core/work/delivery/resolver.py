"""Run the resolver in the delivery's worktree."""

from abc import ABC, abstractmethod
from typing import Self

from fugue.core.agents import Access, AgentRunner, Job, Prompts, Role
from fugue.core.agents.claude import ClaudeAdapter
from fugue.core.gitops import Worktree
from fugue.core.reporting import Reporter
from fugue.core.work.delivery.resolution import Resolution


class Resolver(ABC):
    @abstractmethod
    async def run(
        self, worktree: Worktree, input: str, attempt: int, reporter: Reporter
    ) -> Resolution:
        """Edit the conflicted files and report how the attempt ended."""


class SdkResolver(Resolver):
    RESOLVE_SECONDS = 1800.0

    def __init__(self, runner: AgentRunner, prompts: Prompts) -> None:
        self._runner = runner
        self._prompts = prompts

    @classmethod
    def default(cls) -> Self:
        return cls(AgentRunner({"claude": ClaudeAdapter()}), Prompts())

    async def run(
        self, worktree: Worktree, input: str, attempt: int, reporter: Reporter
    ) -> Resolution:
        job = Job(
            role=Role.RESOLVER,
            name="resolver" if attempt == 1 else f"resolver {attempt}",
            instructions=self._prompts.agent(Role.RESOLVER),
            input=input,
            cwd=worktree.path,
            access=Access.WORKTREE,
            timeout=self.RESOLVE_SECONDS,
        )
        return Resolution.parse(await self._runner.run(job, reporter))
