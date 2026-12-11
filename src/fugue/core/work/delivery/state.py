"""What a delivery run learns."""

from dataclasses import dataclass, field

from fugue.core.flow import DeliveryKind, ReadyToMerge, TicketContext, UnitsCheck, WorktreeState
from fugue.core.gitops import BranchLock
from fugue.core.work.delivery.resolution import Resolution
from fugue.core.work.delivery.resolver import Resolver
from fugue.models import PullRequest, Ticket


@dataclass
class DeliveryState(WorktreeState):
    kind: DeliveryKind | None = None
    lock: BranchLock | None = None
    pull_lock: BranchLock | None = None
    pull: PullRequest | None = None
    units: UnitsCheck | None = None
    closing: list[tuple[Ticket, str]] = field(default_factory=list)
    ready: ReadyToMerge | None = None
    approved_sha: str | None = None
    conflicted: tuple[str, ...] = ()
    resolver: Resolver | None = None
    resolution: Resolution | None = None
    resolver_runs: int = 0
    context_fetched: bool = False
    context: TicketContext | None = None
