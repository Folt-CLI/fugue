"""Ask whether to fix a batch and run one implementation round."""

from fugue.core.flow.actions.action import Action
from fugue.core.flow.actions.ask_to_fix import AskToFix
from fugue.core.flow.actions.wait_for_checks import WaitForChecks
from fugue.core.gitops import CommitInfo, Worktree
from fugue.core.work.batch.build import BuildBatch
from fugue.core.work.batch.pick import Batch
from fugue.core.work.unit.agents import Review, UnitAgents
from fugue.models import ChecksResult, PullRequest, Ticket


class FixBatch(Action):
    async def perform(
        self,
        batch: Batch,
        *,
        agents: UnitAgents,
        parent: Ticket,
        worktree: Worktree,
        pull: PullRequest,
        base_head: str,
        field: str,
        started_status: str,
        review: Review | None = None,
        checks: ChecksResult | None = None,
    ) -> dict[int, list[CommitInfo]]:
        if (review is None) == (checks is None):
            raise ValueError("give exactly one of review and checks")

        if checks is not None:
            failed = ", ".join(check.name for check in checks.failed)
            reason = f"The checks failed: {failed}"
            log = await WaitForChecks(self.github, self.reporter).failure_log(
                checks, allow_unavailable=True
            )
            feedback = (
                "The checks failed. Each fix commit carries the tag of the unit whose code it "
                f"changes.\n\n{log}"
            )
            move = None
        else:
            assert review is not None
            reason = f"The review found {len(review.blocking)} blocking finding(s)"
            tickets = [unit.ticket for unit in batch.units if unit.ticket.number in review.by_unit]
            numbers = ", ".join(f"#{ticket.number}" for ticket in tickets)
            sections = [
                f"Fix the findings unit by unit, in this order: {numbers}. Fix all of one unit's "
                "findings before the next unit. Each fix commit carries the tag of the "
                "finding's unit."
            ]
            for ticket in tickets:
                sections.append(f"## Findings on #{ticket.number}: {ticket.title}")
                sections.extend(review.by_unit[ticket.number])
            if review.non_blocking:
                sections.append(
                    "Also fix these non-blocking points:\n"
                    + "\n".join(f"- {point}" for point in review.non_blocking)
                )
            feedback = "\n\n".join(sections)
            move = review.by_unit.keys()

        note = await AskToFix(self.github, self.reporter).perform(reason, feedback)
        if note:
            feedback = f"{feedback}\n\nNote from the developer: {note}".strip()
        return await BuildBatch(self.github, self.reporter).perform(
            batch,
            agents=agents,
            parent=parent,
            worktree=worktree,
            pull=pull,
            base_head=base_head,
            field=field,
            started_status=started_status,
            feedback=feedback,
            move=move,
        )
