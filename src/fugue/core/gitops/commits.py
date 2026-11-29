"""Commit and push the changes in a worktree, with pygit2 and the developer's own identity."""

import asyncio
from pathlib import Path

import pygit2
from pydantic import BaseModel, ConfigDict

from fugue.errors import RepositoryError


class CommitInfo(BaseModel):
    """A commit as it is in the history: its id, its subject (the first line) and its body."""

    model_config = ConfigDict(frozen=True)

    sha: str
    subject: str
    body: str


class _Rejections(pygit2.RemoteCallbacks):
    """Remembers why a remote refused a pushed branch: a push can fail without raising."""

    def __init__(self, token: str | None) -> None:
        credentials = pygit2.UserPass("x-access-token", token) if token else None
        super().__init__(credentials=credentials)
        self.refused: list[str] = []

    def push_update_reference(self, refname: str, message: str | None) -> None:
        if message:
            self.refused.append(f"{refname}: {message}")


class Commits:
    """Commits and pushes in one worktree.

        commits = Commits(path, token)
        changed = await commits.changes()        # the files with changes
        sha = await commits.commit("Feature[#12]: Add the table\\n\\nSummary: ...")
        await commits.push("feature/5-friends")

    The author is the identity in the repository's Git configuration. `token` is used only to push
    over https.
    """

    def __init__(self, path: Path, token: str | None = None) -> None:
        self._path = path
        self._token = token

    async def changes(self) -> list[str]:
        """The files that have changes: new, changed or deleted."""
        return await asyncio.to_thread(self._changes)

    async def commit(self, message: str) -> str:
        """Commit every change and return the new commit's id. A worktree with no change is
        refused, because a unit that changes nothing has failed."""
        return await asyncio.to_thread(self._commit, message)

    async def push(self, branch: str) -> None:
        """Push `branch` to origin. A push origin refuses (it has moved ahead) is an error; it is
        never forced."""
        await asyncio.to_thread(self._push, branch)

    async def since(self, base: str) -> list[CommitInfo]:
        """The commits on the worktree's branch after `base`, oldest first."""
        return await asyncio.to_thread(self._since, base)

    async def diff_since(self, base: str) -> str:
        """The changes the branch has made since `base`, as a unified diff."""
        return await asyncio.to_thread(self._diff_since, base)

    async def is_ancestor(self, base: str) -> bool:
        """Whether `base` is still part of the branch: false when the history before it was
        rewritten (a reset, a rebase)."""
        return await asyncio.to_thread(self._is_ancestor, base)

    def writable_git_paths(self, branch: str) -> tuple[Path, ...]:
        """The folders of Git's data that a commit on `branch` in this worktree has to write to.

        A worktree's own Git data and the objects and branch refs it shares live outside its
        folder, so a sandbox that only lets an agent write in the worktree refuses to commit. These
        are the narrowest folders that let it commit; they let it move the other branches of the
        same kind too, which Fugue's checks of what it committed would catch only on this one."""
        repo = self._open()
        gitdir = Path(repo.path)
        common = gitdir
        marker = gitdir / "commondir"
        if marker.is_file():
            common = (gitdir / marker.read_text(encoding="utf-8").strip()).resolve()
        parent = Path(branch).parent
        return (
            gitdir,
            common / "objects",
            common / "refs" / "heads" / parent,
            common / "logs" / "refs" / "heads" / parent,
        )

    async def head(self) -> str:
        """The id of the commit the worktree is on."""
        return await asyncio.to_thread(lambda: str(self._open().head.target))

    # ----- blocking work, run off the event loop -----

    def _open(self) -> pygit2.Repository:
        return pygit2.Repository(str(self._path))

    def _since(self, base: str) -> list[CommitInfo]:
        repo = self._open()
        walker = repo.walk(repo.head.target, pygit2.enums.SortMode.TOPOLOGICAL)
        walker.hide(pygit2.Oid(hex=base))
        found = []
        for commit in walker:
            subject, _, body = commit.message.partition("\n")
            found.append(CommitInfo(sha=str(commit.id), subject=subject, body=body.strip()))
        return list(reversed(found))

    def _diff_since(self, base: str) -> str:
        repo = self._open()
        before = repo.get(pygit2.Oid(hex=base))
        if not isinstance(before, pygit2.Commit):
            raise RepositoryError(f"{base} is not a commit")
        return str(repo.diff(before, repo.head.peel(pygit2.Commit)).patch or "")

    def _is_ancestor(self, base: str) -> bool:
        repo = self._open()
        head, was = repo.head.target, pygit2.Oid(hex=base)
        return bool(head == was or repo.descendant_of(head, was))

    def _changes(self) -> list[str]:
        return sorted(self._open().status())

    def _commit(self, message: str) -> str:
        repo = self._open()
        status = repo.status()
        if not status:
            raise RepositoryError(f"there is nothing to commit in {self._path}")
        try:
            author = repo.default_signature
        except KeyError:
            raise RepositoryError(
                "Git has no identity to commit with: set user.name and user.email"
            ) from None
        for path, flags in status.items():
            if flags & (pygit2.enums.FileStatus.WT_DELETED | pygit2.enums.FileStatus.INDEX_DELETED):
                repo.index.remove(path)
        repo.index.add_all()
        repo.index.write()
        tree = repo.index.write_tree()
        parent = [] if repo.head_is_unborn else [repo.head.target]
        commit = repo.create_commit("HEAD", author, author, message, tree, parent)
        return str(commit)

    def _push(self, branch: str) -> None:
        repo = self._open()
        callbacks = _Rejections(self._token)
        refspec = f"refs/heads/{branch}:refs/heads/{branch}"
        try:
            repo.remotes["origin"].push([refspec], callbacks=callbacks)
        except (pygit2.GitError, KeyError) as error:
            raise RepositoryError(f"could not push {branch}: {error}") from error
        if callbacks.refused:
            raise RepositoryError(
                f"origin refused {branch}: {'; '.join(callbacks.refused)}. "
                f"Bring the branch up to date with origin, then run again"
            )
