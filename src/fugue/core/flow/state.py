"""The shapes of state and dependencies that flows share."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from fugue.core.flow.checkpoint import Checkpoint
from fugue.core.github import Github
from fugue.core.gitops import Worktree
from fugue.core.reporting import Reporter
from fugue.errors import FlowError
from fugue.models import Ticket

if TYPE_CHECKING:
    from fugue.core.flow.run import Run


@dataclass
class TicketState:
    """What a flow that starts from a ticket learns about it."""

    number: int
    ticket: Ticket | None = None
    details: dict[str, str] = field(default_factory=dict)
    status: str | None = None

    @property
    def read_ticket(self) -> Ticket:
        """The ticket, once it has been read."""
        if self.ticket is None:
            raise RuntimeError("the ticket has not been read yet")
        return self.ticket


@dataclass
class WorktreeState(TicketState):
    """A ticket flow that also works in a worktree."""

    worktree: Worktree | None = None


@dataclass(frozen=True)
class FlowDeps[ConfigT]:
    """What every step of a flow uses and never changes."""

    github: Github
    config: ConfigT
    reporter: Reporter
    checkpoint: Checkpoint
    run_id: str = ""
    run: "Run | None" = None

    async def converse(self, purpose: str, *, context: str = "") -> None:
        """Talk through a purpose with the run's conversation agent before continuing."""
        if self.run is None:
            raise FlowError("A conversation needs an active run.")
        await self.run.converse(purpose, context=context)
