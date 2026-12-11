"""What the unit flow asks of its agents. The agent layer chooses how to run each job."""

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from fugue.core.gitops import Worktree
from fugue.core.reporting import Reporter
from fugue.core.work.unit.custom_steps import CustomAgentStep
from fugue.core.work.unit.decision import Decision
from fugue.errors import FlowError
from fugue.models import PullRequest, Ticket

if TYPE_CHECKING:
    from fugue.core.work.batch import Batch
    from fugue.core.work.unit.state import UnitState


class Review(BaseModel):
    """What the reviewer found. Only a blocking finding sends the unit back. `blocking` are the
    conversations still open on the pull request, and `non_blocking` the findings that wait to be
    filed as tickets."""

    model_config = ConfigDict(frozen=True)

    blocking: tuple[str, ...] = ()
    non_blocking: tuple[str, ...] = ()
    by_unit: dict[int, tuple[str, ...]] = {}
    decision: Decision | None = None


class UnitAgents(ABC):
    """The unit's plan, implementation, review and custom agents."""

    @abstractmethod
    async def plan(self, state: "UnitState", reporter: Reporter) -> str:
        """Read the M ticket and write the unit's plan. Returns a short note."""

    async def plan_batch(
        self, batch: "Batch", parent: Ticket, worktree: Worktree, reporter: Reporter
    ) -> dict[int, str]:
        """Return one validated plan per new unit of the batch."""
        raise FlowError("no batch plan is set")

    @abstractmethod
    async def implement(self, state: "UnitState", feedback: str, reporter: Reporter) -> str:
        """Change the code in the worktree and commit it there, with the subject and body the
        unit's commits must have. Returns a short note. `feedback` is what has to be fixed (a
        failed custom command, a blocking finding, a failed CI check, a bad commit or a note
        from the developer) and is empty the first time. The agent never pushes."""

    async def implement_batch(
        self,
        batch: "Batch",
        parent: Ticket,
        worktree: Worktree,
        pull: PullRequest | None,
        feedback: str,
        reporter: Reporter,
    ) -> str:
        """Implement and commit the units of a batch in order."""
        raise FlowError("no batch implementation is set")

    @abstractmethod
    async def review(self, state: "UnitState", reporter: Reporter) -> Review:
        """Read the unit's commits and report what blocks them."""

    async def review_batch(
        self,
        batch: "Batch",
        parent: Ticket,
        pull: PullRequest,
        worktree: Worktree,
        base_head: str,
        reporter: Reporter,
    ) -> Review:
        """Review the batch's commits and report what blocks them."""
        raise FlowError("no batch review is set")

    async def open_findings(self, state: "UnitState") -> tuple[str, ...]:
        """The review findings still open on the unit's pull request, for a continued run."""
        return ()

    async def custom(
        self, state: "UnitState", step: CustomAgentStep, name: str, reporter: Reporter
    ) -> str:
        """Run a custom agent and return its answer."""
        raise FlowError("no custom agent is set")


class UnsetAgents(UnitAgents):
    """Used while no agent is set: the plan and the review are skipped, and the implementation
    cannot be, because nothing would change."""

    async def plan(self, state: "UnitState", reporter: Reporter) -> str:
        return "no agent set"

    async def implement(self, state: "UnitState", feedback: str, reporter: Reporter) -> str:
        raise FlowError("no implementation agent is set, so nothing can be changed")

    async def implement_batch(
        self,
        batch: "Batch",
        parent: Ticket,
        worktree: Worktree,
        pull: PullRequest | None,
        feedback: str,
        reporter: Reporter,
    ) -> str:
        raise FlowError("no implementation agent is set, so nothing can be changed")

    async def review(self, state: "UnitState", reporter: Reporter) -> Review:
        return Review()

    async def review_batch(
        self,
        batch: "Batch",
        parent: Ticket,
        pull: PullRequest,
        worktree: Worktree,
        base_head: str,
        reporter: Reporter,
    ) -> Review:
        return Review()
