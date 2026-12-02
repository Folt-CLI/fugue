"""What an M run learns."""

from dataclasses import dataclass, field

from fugue.core.flow import TicketState
from fugue.models import Ticket


@dataclass
class LogicState(TicketState):
    """The M, the tickets it builds on, and how far the run got.

    `builds_on` are the tickets the M names in its Builds on section, read once at the start: they
    are, with the M, all the analysis agent is given. `started` says the M was moved to S1, so a
    run that stops puts it back to S0. `units` are the unit tickets created from the logic."""

    builds_on: list[Ticket] = field(default_factory=list)
    started: bool = False
    units: list[Ticket] = field(default_factory=list)
