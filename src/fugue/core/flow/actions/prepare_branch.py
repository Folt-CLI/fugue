"""Create the branch and the worktree a ticket is worked in."""

from pathlib import Path

from fugue.core.flow.actions.action import Action
from fugue.core.flow.naming import Naming
from fugue.core.gitops import Worktree, Worktrees
from fugue.core.reporting import WorktreeReady
from fugue.models import Ticket


class PrepareBranch(Action):
    async def perform(
        self,
        ticket: Ticket,
        *,
        base: str | None = None,
        root: Path | None = None,
        slug_length: int = 40,
        ahead: bool = False,
        branch: str | None = None,
    ) -> Worktree:
        """A worktree on the ticket's branch, started from the latest `origin/<base>`.

        `base` defaults to the repository's default branch. The worktree goes in `root`, by
        default `.worktrees`, in a folder named like the branch (`.worktrees/feature/1-title`).
        The default and a relative `root` are relative to the main checkout. A worktree that
        already exists for the branch is reused. With `branch`, use that branch name.
        With `ahead`, a branch with commits on top of origin's is kept instead of refused.
        """
        repository = self.github.repository
        start = base or await self.github.branch.default()
        folder = repository.main_root / (root or ".worktrees")
        if branch is None:
            branch = Naming(slug_length).branch(ticket)
        worktrees = Worktrees(repository, self.github.config.token.get_secret_value())
        worktree = await worktrees.start(branch, start, folder / branch, ahead=ahead)
        await self.reporter.report(
            WorktreeReady(
                path=str(worktree.path),
                branch=worktree.branch,
                base=worktree.base,
                new_branch=worktree.new_branch,
                reused=worktree.reused,
            )
        )
        return worktree
