"""Push a batch to the M's pull request and finish it when checks pass."""

from fugue.core.flow.actions.action import Action
from fugue.core.flow.actions.move_status import MoveStatus
from fugue.core.flow.actions.open_pull_request import OpenPullRequest
from fugue.core.flow.actions.wait_for_checks import WaitForChecks
from fugue.core.gitops import Commits, Worktree
from fugue.core.reporting import PullRequestReady
from fugue.core.work.batch.pick import Batch
from fugue.errors import FlowError
from fugue.models import ChecksResult, PullRequest, Ticket


class PushBatch(Action):
    async def perform(self, batch: Batch, *, parent: Ticket, worktree: Worktree) -> PullRequest:
        if not batch.units:
            raise FlowError("there is nothing to push: the batch has no units")

        first, *rest = batch.units
        commits = Commits(worktree.path, self.github.config.token.get_secret_value())
        pull = await OpenPullRequest(self.github, self.reporter).perform(
            commits,
            branch=worktree.branch,
            base=worktree.base,
            owner=parent,
            unit=first.ticket,
            more_units=tuple(unit.ticket for unit in rest),
        )
        await self.reporter.report(PullRequestReady(pull=pull))
        return pull


class FinishBatch(Action):
    async def perform(
        self,
        batch: Batch,
        *,
        pull: PullRequest,
        worktree: Worktree,
        field: str,
        done_status: str,
        timeout: float,
        interval: float,
        grace: float,
    ) -> ChecksResult:
        result = await WaitForChecks(self.github, self.reporter).perform(
            pull.number,
            await Commits(worktree.path).head(),
            timeout=timeout,
            interval=interval,
            grace=grace,
            fail_on_cancelled=True,
        )
        if not result.waited or result.passed:
            move = MoveStatus(self.github, self.reporter)
            for unit in batch.units:
                await move.perform(unit.ticket.number, field=field, to=done_status)
        return result
