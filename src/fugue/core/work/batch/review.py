"""Move the units to review and review them together."""

from fugue.core.flow.actions.action import Action
from fugue.core.flow.actions.move_status import MoveStatus
from fugue.core.gitops import Worktree
from fugue.core.work.batch.pick import Batch
from fugue.core.work.size import Size
from fugue.core.work.unit.agents import Review, UnitAgents
from fugue.models import PullRequest, Ticket


class ReviewBatch(Action):
    async def perform(
        self,
        batch: Batch,
        *,
        agents: UnitAgents,
        parent: Ticket,
        pull: PullRequest,
        worktree: Worktree,
        base_head: str,
        field: str,
        review_status: str,
    ) -> Review:
        if all(unit.size is Size.XS for unit in batch.units):
            return Review()

        move_status = MoveStatus(self.github, self.reporter)
        for unit in batch.units:
            await move_status.perform(unit.ticket.number, field=field, to=review_status)
        return await agents.review_batch(batch, parent, pull, worktree, base_head, self.reporter)
