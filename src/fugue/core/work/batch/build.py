"""Build a batch and check each unit's commits before delivery."""

from collections.abc import Collection

from fugue.core.flow.actions.action import Action
from fugue.core.flow.actions.move_status import MoveStatus
from fugue.core.gitops import CommitInfo, Commits, Worktree
from fugue.core.gitops.commits import UNIT_TAG
from fugue.core.work.batch.pick import Batch
from fugue.core.work.unit.agents import UnitAgents
from fugue.core.work.unit.commit import CommitMessage
from fugue.errors import FlowError
from fugue.models import PullRequest, Ticket


class BuildBatch(Action):
    TRIES = 3

    async def perform(
        self,
        batch: Batch,
        *,
        agents: UnitAgents,
        parent: Ticket,
        worktree: Worktree,
        pull: PullRequest | None,
        base_head: str,
        field: str,
        started_status: str,
        feedback: str = "",
        move: Collection[int] | None = None,
    ) -> dict[int, list[CommitInfo]]:
        move_status = MoveStatus(self.github, self.reporter)
        for unit in batch.units:
            if move is None or unit.ticket.number in move:
                await move_status.perform(unit.ticket.number, field=field, to=started_status)

        messages = {unit.ticket.number: CommitMessage(unit.ticket, parent) for unit in batch.units}
        commits = Commits(worktree.path)
        starting_commit = await commits.head()
        done = {unit.number for unit in batch.done}
        completed: set[str] = set()
        # A partial move to Done can leave published commits from this range in an earlier batch.
        if done and pull is not None:
            for commit in await commits.since(base_head):
                tag = UNIT_TAG.match(commit.subject)
                if tag is not None and int(tag[1]) in done:
                    completed.add(commit.sha)
            if completed:
                completed.difference_update(commit.sha for commit in await commits.since(pull.sha))
        failures = 0
        while True:
            await agents.implement_batch(batch, parent, worktree, pull, feedback, self.reporter)
            if not await commits.is_ancestor(base_head):
                raise FlowError(
                    f"the history before this run was rewritten in {worktree.path}: "
                    f"{base_head[:7]} is no longer part of {worktree.branch}"
                )

            by_unit: dict[int, list[CommitInfo]] = {number: [] for number in messages}
            problems: list[str] = []
            history = await commits.since(base_head)
            if completed.difference(commit.sha for commit in history):
                raise FlowError("the history of units already marked Done was rewritten")
            for commit in history:
                if commit.sha in completed:
                    continue
                tag = UNIT_TAG.match(commit.subject)
                if tag is None:
                    problems.append(f"{commit.sha[:7]}: `{commit.subject}` has no unit tag")
                elif (number := int(tag[1])) not in by_unit:
                    problems.append(
                        f"#{number}: {commit.sha[:7]}: `{commit.subject}` is outside the batch"
                    )
                else:
                    by_unit[number].append(commit)

            for number, message in messages.items():
                if not by_unit[number]:
                    problems.append(f"#{number}: no commit starts with `{message.expected}`")
                for commit in by_unit[number]:
                    problems.extend(f"#{number}: {problem}" for problem in message.problems(commit))

            leftover = await commits.changes()
            if leftover:
                problems.append(
                    "These files are uncommitted: " + ", ".join(leftover) + ". Check that they "
                    "really are leftovers of your work and delete them, or commit what belongs."
                )
            if not problems:
                return by_unit
            failures += 1
            if failures >= self.TRIES:
                raise FlowError(
                    f"the commits are still wrong after {self.TRIES} tries: " + "; ".join(problems)
                )
            feedback = (
                "Fix the commits (amend or reword them, they are not pushed):\n"
                f"Batch starting commit: `{starting_commit}`\n\n"
                + "\n".join(f"- {problem}" for problem in problems)
            )
