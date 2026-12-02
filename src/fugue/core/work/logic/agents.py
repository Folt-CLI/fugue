"""What the M flow asks of its agents. The flow knows only these jobs; how they are done (which
model, which SDK) is the agent layer's business."""

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from fugue.core.reporting import Reporter
from fugue.core.work.logic.versions import Analysis
from fugue.errors import FlowError

if TYPE_CHECKING:
    from fugue.core.work.logic.state import LogicState


class LogicAgents(ABC):
    """The agents of an M: the analysis agent."""

    @abstractmethod
    async def analyse(
        self, state: "LogicState", reporter: Reporter, *, first: int, request: str = ""
    ) -> Analysis:
        """Write versions of the M's logic, numbered from `first`, and the Analysis section that
        compares every version so far. `request` is the developer's idea or note, when this is not
        the first round. The agent may ask the developer."""


class UnsetLogicAgents(LogicAgents):
    """Used while no agent is set: there is nothing that could write the logic."""

    async def analyse(
        self, state: "LogicState", reporter: Reporter, *, first: int, request: str = ""
    ) -> Analysis:
        raise FlowError("no analysis agent is set, so no logic can be written")
