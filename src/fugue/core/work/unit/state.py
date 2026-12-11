"""What a unit run learns."""

import asyncio
from dataclasses import dataclass, field

from fugue.core.flow import WorktreeState
from fugue.core.gitops import BranchLock, CommitInfo
from fugue.core.work.size import Size
from fugue.core.work.unit.agents import UnitAgents, UnsetAgents
from fugue.core.work.unit.custom_steps import ScheduledStep
from fugue.core.work.unit.decision import Decision
from fugue.core.work.unit.verification import Verification
from fugue.models import ChecksResult, PullRequest, Ticket


@dataclass
class UnitState(WorktreeState):
    """The unit, the M it belongs to (if any), and the worktree it is worked in.

    The branch and worktree belong to the `parent`, not to the unit: every unit of an M is a
    commit on the M's branch. A unit with no parent is its own delivery and has its own branch.
    `size` (XS or S) chooses the `pipeline`, the stages the run goes
    through once the worktree is ready. `agents` do the plan, the implementation and the review.
    `base_head` is the commit the branch was on before this run, and `commits` are the ones
    the agent made on top of it. When `continuing` a stopped run, `base_head` is the commit
    before the unit's first commit, `commits` include those of earlier runs, and `others` are the
    commits after `base_head` that are not this unit's. `feedback` is what the next
    implementation has to fix, and `reason` says in a line why the run goes back (it is empty when
    nothing failed). `decision` is the one the last agent raised, until a person answers it.
    `lock` is held while the run works in the worktree."""

    parent: Ticket | None = None
    lock: BranchLock | None = None
    pull: PullRequest | None = None
    checks: ChecksResult | None = None
    size: Size | None = None
    pipeline: tuple[ScheduledStep, ...] = ()
    next_position: int = 0
    started: int = 0  # furthest position started in the pipeline, counted from one
    implementation_position: int = 0
    pause_changed: asyncio.Event | None = None
    schedule_closed: bool = False
    push_enabled: bool = True
    verification: Verification = Verification.COMPLETE
    agents: UnitAgents = field(default_factory=UnsetAgents)
    commits: list[CommitInfo] = field(default_factory=list)
    format_tries: dict[int, int] = field(default_factory=dict)
    base_head: str = ""
    continuing: bool = False
    others: frozenset[str] = frozenset()
    feedback: str = ""
    reason: str = ""
    plan: str = ""
    plans: int = 0
    implementations: int = 0
    reviews: int = 0
    custom_agent_attempts: dict[int, int] = field(default_factory=dict)
    non_blocking: tuple[str, ...] = ()
    decision: Decision | None = None

    def stage_occurrence(self, stage: str) -> int:
        """Number the stage at the current pipeline position."""
        return self.pipeline[: self.next_position].count(stage) + 1

    @property
    def owner(self) -> Ticket:
        """The ticket whose branch, worktree and pull request this run works in: the M above the
        unit, or the unit itself when it has no M."""
        return self.parent or self.read_ticket
