"""Merge a pull request's base into its worktree."""

from dataclasses import dataclass
from pathlib import Path

from fugue.core.flow.actions.action import Action
from fugue.core.flow.actions.prepare_branch import PrepareBranch
from fugue.core.gitops import Commits, Worktree
from fugue.models import PullRequest, Ticket


@dataclass(frozen=True)
class BaseMerge:
    worktree: Worktree
    conflicted: tuple[str, ...]
    resumed: str | None = None


class MergeBase(Action):
    PARTS = ("Prepare the worktree", "Merge the base branch")

    async def perform(
        self,
        ticket: Ticket,
        pull: PullRequest,
        *,
        base: str,
        root: Path | None,
        slug_length: int,
    ) -> BaseMerge:
        async with self.part(self.PARTS[0]):
            worktree = await PrepareBranch(self.github, self.reporter).perform(
                ticket, base=base, root=root, slug_length=slug_length, branch=pull.head, ahead=True
            )
        async with self.part(self.PARTS[1]):
            token = self.github.config.token.get_secret_value()
            commits = Commits(worktree.path, token)
            resumed = await commits.merged_base(base)
            if resumed is not None:
                return BaseMerge(worktree, (), resumed=resumed)
            conflicted = await commits.merge(base)
        return BaseMerge(worktree=worktree, conflicted=tuple(conflicted))
