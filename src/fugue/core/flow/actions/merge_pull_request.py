"""Merge an M's pull request, after asking."""

from fugue.core.flow.actions.action import Action
from fugue.core.reporting import PERMISSION, Ask, Message
from fugue.errors import FlowStopped
from fugue.models import PullRequest


class MergePullRequest(Action):
    async def perform(self, pull: PullRequest) -> PullRequest:
        """Ask whether to merge, and merge with a merge commit, so every unit's commit and tag
        stay in history. The question is a permission: a run with `auto` answers yes. A no stops
        the run and leaves the pull request open."""
        answer = await self.reporter.ask(
            Ask(
                text=f"Merge #{pull.number} {pull.title} into {pull.base}?",
                default="yes",
                tags=(PERMISSION,),
            )
        )
        if answer.value != "yes":
            raise FlowStopped(f"#{pull.number} was left open.")
        merged = await self.github.pr.merge(pull.number)
        await self.reporter.report(Message(text=f"Merged #{pull.number} into {pull.base}"))
        return merged
