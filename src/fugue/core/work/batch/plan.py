"""Plan the new units of a batch before moving their statuses."""

from fugue.core.flow.actions.action import Action
from fugue.core.flow.actions.move_status import MoveStatus
from fugue.core.gitops import Worktree
from fugue.core.work.batch.pick import Batch
from fugue.core.work.unit.agents import UnitAgents
from fugue.core.work.unit.sdk_agents import PLAN_NAME
from fugue.models import Ticket


class PlanBatch(Action):
    async def perform(
        self,
        batch: Batch,
        *,
        agents: UnitAgents,
        parent: Ticket,
        worktree: Worktree,
        field: str,
        analysis_status: str,
        ready_status: str,
    ) -> dict[int, str]:
        if all(unit.continued for unit in batch.units):
            return {}

        plans = await agents.plan_batch(batch, parent, worktree, self.reporter)
        for number, section in plans.items():
            await self.github.artifact.put(number, PLAN_NAME, section, type="plan")

        move_status = MoveStatus(self.github, self.reporter)
        for number in plans:
            await move_status.perform(number, field=field, to=analysis_status)
            await move_status.perform(number, field=field, to=ready_status)
        return plans
