"""Push an M's branch and open its pull request, or add a unit to the one that is open."""

from collections.abc import Sequence

from fugue.core.flow.actions.action import Action
from fugue.core.flow.pull_body import PullBody
from fugue.core.gitops import Commits
from fugue.core.reporting import Message
from fugue.models import PullRequest, Ticket


class OpenPullRequest(Action):
    PARTS = (
        "Push the branch",
        "Find the pull request",
        "Open or update the pull request",
        "Link the ticket to the pull request",
    )

    async def perform(
        self,
        commits: Commits,
        *,
        branch: str,
        base: str,
        owner: Ticket,
        unit: Ticket,
        more_units: Sequence[Ticket] = (),
    ) -> PullRequest:
        """Push `branch`, update its pull request and link `owner` in Development.

        The pull request is the owner's: one for the branch, opened ready for review on the first
        push and titled after the owner, the M above the unit or the unit itself when it has none.
        An M's description lists its units, and each later unit is added to it. A unit that is its
        own owner has no list. Each push ensures the owner is linked. Failures to update the
        description or link the owner are warnings, because the push is already done."""
        async with self.part(self.PARTS[0]):
            await commits.push(branch)
        await self.reporter.report(Message(text=f"Pushed {branch}"))
        async with self.part(self.PARTS[1]):
            pull = await self.github.pr.for_branch(branch)
        async with self.part(self.PARTS[2]) as part:
            if pull is None:
                body = PullBody.empty(owner, unit)
                if owner.number != unit.number:
                    for extra in more_units:
                        body = PullBody.with_unit(body, extra)
                pull = await self.github.pr.create(
                    PullBody.title(owner),
                    body,
                    head=branch,
                    base=base,
                )
                part.detail = f"opened #{pull.number}"
            elif owner.number == unit.number:
                part.detail = f"#{pull.number} updated by the push"
            else:
                body = pull.body
                added = []
                for listed_unit in (unit, *more_units):
                    updated = PullBody.with_unit(body, listed_unit)
                    if updated != body:
                        added.append(f"#{listed_unit.number}")
                        body = updated
                if not added:
                    part.detail = f"#{pull.number} already lists it"
                else:
                    try:
                        pull = await self.github.pr.edit(pull.number, body=body)
                        part.detail = f"#{pull.number} updated"
                    except Exception as error:
                        numbers = ", ".join(added)
                        await self.reporter.report(
                            Message(
                                text=f"Could not list {numbers} in the pull request: {error}",
                                level="warning",
                            )
                        )
                        part.detail = "not updated"
        async with self.part(self.PARTS[3]) as part:
            try:
                linked = await self.github.pr.link_issue(pull.number, owner.url)
                part.detail = "linked" if linked else "already linked"
            except Exception as error:
                reference = self._reference(owner)
                await self.reporter.report(
                    Message(
                        text=f"Could not link {reference} to the pull request: {error}",
                        level="warning",
                    )
                )
                part.detail = "not linked"
        return pull
