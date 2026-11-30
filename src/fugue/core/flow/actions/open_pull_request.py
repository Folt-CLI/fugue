"""Push an M's branch and open its pull request, or add a unit to the one that is open."""

from fugue.core.flow.actions.action import Action
from fugue.core.flow.pull_body import PullBody
from fugue.core.gitops import Commits
from fugue.core.reporting import Message
from fugue.models import PullRequest, Ticket


class OpenPullRequest(Action):
    PARTS = ("Push the branch", "Find the pull request", "Open or update the pull request")

    async def perform(
        self, commits: Commits, *, branch: str, base: str, owner: Ticket, unit: Ticket
    ) -> PullRequest:
        """Push `branch`, then make sure its pull request lists `unit`.

        The pull request is the owner's: one for the branch, opened ready for review on the first
        push and titled after the owner, the M above the unit or the unit itself when it has none.
        An M's description lists its units, and each later unit is added to it. A unit that is its
        own owner has no list. A failure to update the description is a warning, because the push
        is already done."""
        async with self.part(self.PARTS[0]):
            await commits.push(branch)
        await self.reporter.report(Message(text=f"Pushed {branch}"))
        async with self.part(self.PARTS[1]):
            pull = await self.github.pr.for_branch(branch)
        async with self.part(self.PARTS[2]) as part:
            if pull is None:
                pull = await self.github.pr.create(
                    PullBody.title(owner),
                    PullBody.empty(owner, unit),
                    head=branch,
                    base=base,
                )
                part.detail = f"opened #{pull.number}"
                return pull
            if owner.number == unit.number:
                part.detail = f"#{pull.number} updated by the push"
                return pull
            body = PullBody.with_unit(pull.body, unit)
            if body == pull.body:
                part.detail = f"#{pull.number} already lists it"
                return pull
            try:
                pull = await self.github.pr.edit(pull.number, body=body)
                part.detail = f"#{pull.number} updated"
            except Exception as error:  # the push is done: say what failed and go on
                await self.reporter.report(
                    Message(
                        text=f"Could not list #{unit.number} in the pull request: {error}",
                        level="warning",
                    )
                )
                part.detail = "not updated"
            return pull
