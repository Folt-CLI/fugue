"""What a delivery run learns."""

from dataclasses import dataclass, field

from fugue.core.flow import (
    DeliveryKind,
    ParentTickets,
    ReadyToMerge,
    TicketContext,
    UnitsCheck,
    WorktreeState,
)
from fugue.core.gitops import BranchLock
from fugue.core.work.delivery.answers import SettledDecision
from fugue.core.work.delivery.lookup import Lookup
from fugue.core.work.delivery.resolution import Resolution
from fugue.core.work.delivery.resolver import Resolver
from fugue.core.work.delivery.review import MergeReview, MergeReviewer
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
    lookup: Lookup | None = None
    resolution: Resolution | None = None
    resolver_runs: int = 0
    context_fetched: bool = False
    context: TicketContext | None = None
    parents: ParentTickets | None = None
    settled: list[SettledDecision] = field(default_factory=list)
    looked_up: set[str] = field(default_factory=set)
    lookups: int = 0
    merge_commit: str | None = None
    reviewer: MergeReviewer | None = None
    review: MergeReview | None = None
    reviews: int = 0
    fix_rounds: int = 0
    findings: tuple[str, ...] = ()
    review_files: tuple[str, ...] = ()
    resolutions: int = 0
    pushed: str | None = None
    resumed_skipped: tuple[int, ...] = ()
