"""The conflicted files and their histories on both sides of the merge."""

from collections.abc import Sequence
from dataclasses import dataclass

from fugue.core.gitops.commits import Commits, SideCommit


@dataclass(frozen=True)
class ResolverInput:
    files: tuple[str, ...]
    ours: tuple[SideCommit, ...]
    theirs: tuple[SideCommit, ...]

    @classmethod
    async def gather(cls, commits: Commits, base: str, files: Sequence[str]) -> "ResolverInput":
        ours, theirs = await commits.sides(base, files)
        return cls(tuple(files), tuple(ours), tuple(theirs))

    def render(self) -> str:
        files = "\n".join(f"- {path}" for path in self.files) or "No conflicted files"
        sections = [f"# Conflicted files\n\n{files}"]
        for name, commits in (("The branch", self.ours), ("The base branch", self.theirs)):
            sections.append(f"# {name}")
            if not commits:
                sections.append("No commits touch these files on this side")
            for commit in commits:
                sections.append(f"## {commit.subject}")
                if commit.body:
                    sections.append(commit.body)
                diff = commit.diff.rstrip("\n")
                sections.append(f"```diff\n{diff}\n```")
        return "\n\n".join(sections)
