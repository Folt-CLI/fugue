"""What an M run learns."""

from dataclasses import dataclass, field

from fugue.core.flow import TicketState
from fugue.core.work.logic.agents import LogicAgents, UnsetLogicAgents
from fugue.core.work.logic.units import UnitProposal
from fugue.core.work.logic.versions import Version
from fugue.models import Ticket


@dataclass
class LogicState(TicketState):
    """The M, the tickets it builds on, and how far the run got.

    `builds_on` are the tickets the M names in its Builds on section, read once at the start: they
    are, with the M, all the analysis agent is given. `started` says the M was moved to S1, so a
    run that stops puts it back to S0. `agents` do the analysis and the split into units.
    `versions` are the logic files attached so far, `analyses` counts the rounds of the analysis
    agent, `recommended` is the number of the version it recommends and `accepted` the one the
    developer accepted. `proposals` are the units the Delegator proposed, and `units` the tickets
    created from them."""

    builds_on: list[Ticket] = field(default_factory=list)
    started: bool = False
    agents: LogicAgents = field(default_factory=UnsetLogicAgents)
    versions: list[Version] = field(default_factory=list)
    analyses: int = 0
    recommended: int | None = None
    accepted: Version | None = None
    proposals: tuple[UnitProposal, ...] = ()
    units: list[Ticket] = field(default_factory=list)
