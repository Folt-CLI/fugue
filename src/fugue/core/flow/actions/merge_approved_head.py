"""Merge a pull request at the head the developer approved."""

from githubkit.exception import RequestError

from fugue.core.flow.actions.action import Action
from fugue.core.flow.actions.check_unit_done import CheckUnitDone
from fugue.core.flow.actions.check_units_done import CheckUnitsDone, UnitsCheck
from fugue.core.flow.actions.decide_delivery import DeliveryKind
from fugue.errors import FlowError, GitHubError
from fugue.models import PullRequest, Ticket


class MergeApprovedHead(Action):
    PARTS = ("Check the head again", "Merge the pull request", "Confirm the merge")

    async def perform(
        self,
        pull: PullRequest,
        sha: str,
        ticket: Ticket,
        *,
        kind: DeliveryKind,
        units: UnitsCheck | None,
        base: str | None,
        field: str,
        done: str,
    ) -> PullRequest:
        if kind is DeliveryKind.M:
            current_units = await CheckUnitsDone(self.github, self.reporter).perform(
                ticket, field=field, done=done
            )
            if (
                units is None
                or {unit.url for unit in current_units.counted}
                != {unit.url for unit in units.counted}
                or {unit.url for unit in current_units.left_out}
                != {unit.url for unit in units.left_out}
            ):
                raise FlowError(f"The units of #{ticket.number} changed after approval")
        else:
            await CheckUnitDone(self.github, self.reporter).perform(ticket, field=field, done=done)

        number = pull.number
        reference = f"Pull request #{number}"
        async with self.part(self.PARTS[0]):
            target = base or await self.github.branch.default()
            current = await self.github.pr.get(number)
            if current.state != "open":
                raise FlowError(f"{reference} is no longer open ({current.state})")
            if current.sha != sha:
                raise FlowError(f"{reference} head changed from {sha} to {current.sha}")
            if current.base != pull.base:
                raise FlowError(
                    f"{reference} targets {current.base}, approved base was {pull.base}"
                )
            if current.base != target:
                raise FlowError(f"{reference} targets {current.base}, expected {target}")

        merge_detail = ""
        async with self.part(self.PARTS[1]) as part:
            try:
                await self.github.pr.merge_at(number, sha)
            except RequestError as error:
                reason = str(error) or type(error).__name__
                part.detail = f"Merge request failed: {reason}"
                merge_detail = f" ({part.detail})"

        async with self.part(self.PARTS[2]):
            try:
                merged = await self.github.pr.get(number)
                if merged.state != "merged" or merged.base != target:
                    raise FlowError(
                        f"{reference} merge into {target} is not confirmed{merge_detail}"
                    )
                merged_head = (
                    await self.github.pr.merged_head(merged.merge_commit_sha)
                    if merged.merge_commit_sha
                    else None
                )
            except (GitHubError, RequestError) as error:
                reason = str(error) or type(error).__name__
                raise FlowError(
                    f"{reference} merge could not be confirmed: {reason}{merge_detail}"
                ) from error
            if merged_head != sha:
                raise FlowError(
                    f"{reference} merge into {target} is not confirmed for the approved head "
                    f"{sha}{merge_detail}"
                )
        return merged
