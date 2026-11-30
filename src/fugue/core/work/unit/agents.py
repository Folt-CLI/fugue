"""What the unit flow asks of its agents. The flow knows only these three jobs; how they are done
(which model, which SDK) is the agent layer's business."""

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from fugue.core.reporting import Reporter
from fugue.errors import FlowError

if TYPE_CHECKING:
    from fugue.core.work.unit.state import UnitState


class Review(BaseModel):
    """What the reviewer found. Only a blocking finding sends the unit back. `blocking` are the
    conversations still open on the pull request, and `non_blocking` the findings that wait to be
    filed as tickets."""

    model_config = ConfigDict(frozen=True)

    blocking: tuple[str, ...] = ()
    non_blocking: tuple[str, ...] = ()


class UnitAgents(ABC):
    """The agents of a unit: the plan agent, the implementation agent and the reviewer."""

    @abstractmethod
    async def plan(self, state: "UnitState", reporter: Reporter) -> str:
        """Read the M's logic and write the unit's plan. Returns a short note."""

    @abstractmethod
    async def implement(self, state: "UnitState", feedback: str, reporter: Reporter) -> str:
        """Change the code in the worktree and commit it there, with the subject and body the
        unit's commits must have. Returns a short note. `feedback` is what has to be fixed (a
        failed gate, a blocking finding, a failed CI, a bad commit, a note from the developer)
        and is empty the first time. The agent never pushes."""

    @abstractmethod
    async def review(self, state: "UnitState", reporter: Reporter) -> Review:
        """Read the unit's commits and report what blocks them."""


class UnsetAgents(UnitAgents):
    """Used while no agent is set: the plan and the review are skipped, and the implementation
    cannot be, because nothing would change."""

    async def plan(self, state: "UnitState", reporter: Reporter) -> str:
        return "no agent set"

    async def implement(self, state: "UnitState", feedback: str, reporter: Reporter) -> str:
        raise FlowError("no implementation agent is set, so nothing can be changed")

    async def review(self, state: "UnitState", reporter: Reporter) -> Review:
        return Review()
