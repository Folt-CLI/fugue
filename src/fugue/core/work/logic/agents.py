"""What the M flow asks of its agents. The flow knows only these jobs; how they are done (which
model, which SDK) is the agent layer's business."""

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from fugue.core.reporting import Reporter
from fugue.core.work.logic.units import UnitProposal
from fugue.core.work.logic.versions import Analysis
from fugue.errors import FlowError

if TYPE_CHECKING:
    from fugue.core.work.logic.state import LogicState


class LogicAgents(ABC):
    """The agents of an M: the analysis agent and the Delegator."""

    @abstractmethod
    async def analyse(
        self, state: "LogicState", reporter: Reporter, *, first: int, request: str = ""
    ) -> Analysis:
        """Write versions of the M's logic, numbered from `first`, and the Analysis section that
        compares every version so far. `request` is the developer's idea or note, when this is not
        the first round. The agent may ask the developer."""

    @abstractmethod
    async def delegate(self, state: "LogicState", reporter: Reporter) -> tuple[UnitProposal, ...]:
        """Split the M's Solution into unit tickets: each with its type, size, component, what it
        depends on and its body. The Delegator asks the developer nothing."""


class UnsetLogicAgents(LogicAgents):
    """Used while no agent is set: there is nothing that could write the logic."""

    async def analyse(
        self, state: "LogicState", reporter: Reporter, *, first: int, request: str = ""
    ) -> Analysis:
        raise FlowError("no analysis agent is set, so no logic can be written")

    async def delegate(self, state: "LogicState", reporter: Reporter) -> tuple[UnitProposal, ...]:
        raise FlowError("no delegator is set, so the logic cannot be split into units")
