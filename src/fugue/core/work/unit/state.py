"""What a unit run learns."""

from dataclasses import dataclass, field

from fugue.core.flow import WorktreeState
from fugue.core.gitops import BranchLock, CommitInfo
from fugue.core.work.size import Size
from fugue.core.work.unit.agents import UnitAgents, UnsetAgents
from fugue.models import ChecksResult, GateResult, PullRequest, Ticket


@dataclass
class UnitState(WorktreeState):
    """The unit, the M it belongs to (if any), the worktree it is worked in and how the gate went.

    The branch and worktree belong to the `parent`, not to the unit: every unit of an M is a
    commit on the M's branch. A unit with no parent is its own delivery and has its own branch.
    `size` (XS or S) chooses the `pipeline`, the stages the run goes
    through once the worktree is ready. `agents` do the plan, the implementation and the review.
    `base_head` is the commit the branch was on before this run, and `commits` are the ones
    the agent made on top of it. `feedback` is what the next implementation has to fix, and
    `reason` says in a line why the run goes back (it is empty when nothing failed). `lock` is
    held while the run works in the worktree."""

    parent: Ticket | None = None
    lock: BranchLock | None = None
    gate: GateResult | None = None
    pull: PullRequest | None = None
    checks: ChecksResult | None = None
    size: Size | None = None
    pipeline: tuple[str, ...] = ()
    agents: UnitAgents = field(default_factory=UnsetAgents)
    commits: list[CommitInfo] = field(default_factory=list)
    format_tries: int = 0
    base_head: str = ""
    feedback: str = ""
    reason: str = ""
    plan: str = ""
    implementations: int = 0
    reviews: int = 0
    non_blocking: tuple[str, ...] = ()

    @property
    def owner(self) -> Ticket:
        """The ticket whose branch, worktree and pull request this run works in: the M above the
        unit, or the unit itself when it has no M."""
        return self.parent or self.read_ticket
