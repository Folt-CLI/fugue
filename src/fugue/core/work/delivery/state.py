"""What a delivery run learns."""

from dataclasses import dataclass, field

from fugue.core.flow import DeliveryKind, ReadyToMerge, TicketState, UnitsCheck
from fugue.core.gitops import BranchLock
from fugue.models import PullRequest, Ticket


@dataclass
class DeliveryState(TicketState):
    kind: DeliveryKind | None = None
    lock: BranchLock | None = None
    pull_lock: BranchLock | None = None
    pull: PullRequest | None = None
    units: UnitsCheck | None = None
    closing: list[tuple[Ticket, str]] = field(default_factory=list)
    ready: ReadyToMerge | None = None
    approved_sha: str | None = None
