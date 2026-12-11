"""What a run of an M's units learns."""

from dataclasses import dataclass, field

from fugue.core.flow import WorktreeState
from fugue.core.gitops import BranchLock
from fugue.core.work.batch import Batch
from fugue.core.work.unit.agents import Review, UnitAgents, UnsetAgents
from fugue.models import ChecksResult, PullRequest


@dataclass
class RunState(WorktreeState):
    agents: UnitAgents = field(default_factory=UnsetAgents)
    lock: BranchLock | None = None
    batch: Batch | None = None
    base_head: str = ""
    pull: PullRequest | None = None
    review: Review | None = None
    checks: ChecksResult | None = None
    picked: bool = False
