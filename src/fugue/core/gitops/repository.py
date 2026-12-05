"""The Git repository Fugue works in."""

import re
from pathlib import Path
from typing import ClassVar

import pygit2
from pydantic import BaseModel, ConfigDict

from fugue.errors import RepositoryError


class Repository(BaseModel):
    model_config = ConfigDict(frozen=True)

    root: Path
    owner: str
    name: str
    branch: str = ""

    _REMOTE: ClassVar[re.Pattern[str]] = re.compile(
        r"^(?:https://(?:[^@/]+@)?github\.com/|ssh://git@github\.com/|git@github\.com:)"
        r"(?P<owner>[^/]+)/(?P<name>[^/]+?)(?:\.git)?/?$"
    )

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def shared_git_dir(self) -> Path:
        """Git's folder that the main checkout and all of its linked worktrees share."""
        git_dir = Path(pygit2.Repository(str(self.root)).path)
        common = git_dir / "commondir"
        if not common.is_file():
            return git_dir
        return (git_dir / common.read_text(encoding="utf-8").strip()).resolve()

    @property
    def main_root(self) -> Path:
        """The main checkout's folder, which differs from `root` inside a linked worktree.

        A linked worktree of a bare repository has no main checkout, so this is `root`.
        """
        shared = self.shared_git_dir
        if shared == Path(pygit2.Repository(str(self.root)).path).resolve():
            return self.root
        workdir = pygit2.Repository(str(shared)).workdir
        return self.root if workdir is None else Path(workdir)

    @classmethod
    def parse_remote(cls, url: str) -> tuple[str, str]:
        """Owner and name of a GitHub remote URL (https, ssh or scp-style)."""
        match = cls._REMOTE.match(url.strip())
        if match is None:
            raise RepositoryError(f"origin is not a GitHub remote: {url}")
        return match["owner"], match["name"]

    @classmethod
    def discover(cls, directory: Path | None = None) -> "Repository":
        """The repository containing `directory` (default: the current directory)."""
        start = (directory or Path.cwd()).resolve()
        git_dir = pygit2.discover_repository(str(start))
        if git_dir is None:
            raise RepositoryError(f"{start} is not inside a Git repository")
        repo = pygit2.Repository(git_dir)
        if repo.workdir is None:
            raise RepositoryError("a bare repository has no working tree")
        try:
            origin = repo.remotes["origin"]
        except KeyError:
            raise RepositoryError("the repository has no remote named origin") from None
        if origin.url is None:
            raise RepositoryError("origin has no URL")
        owner, name = cls.parse_remote(origin.url)
        branch = "" if repo.head_is_unborn or repo.head_is_detached else repo.head.shorthand
        return cls(root=Path(repo.workdir), owner=owner, name=name, branch=branch)
