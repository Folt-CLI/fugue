"""Commit and push the changes in a worktree, with pygit2 and the developer's own identity."""

import asyncio
import re
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

import pygit2
from pydantic import BaseModel, ConfigDict

from fugue.errors import RepositoryError

UNIT_TAG = re.compile(r"[^\[\n]*\[#(\d+)\]: ")
CONFLICT_MARKER = re.compile(rb"^(?:<{7,}|\|{7,}|>{7,}) [^\r\n]*", re.MULTILINE)


class CommitInfo(BaseModel):
    """A commit as it is in the history: its id, its subject (the first line) and its body."""

    model_config = ConfigDict(frozen=True)

    sha: str
    subject: str
    body: str


class SideCommit(CommitInfo):
    """A commit on one side of a merge and its diff for the conflicted files."""

    diff: str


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

    async def commit_merge(self, message: str, conflicted: Sequence[str]) -> str:
        """Stage the resolved paths, commit the merge in progress and return the new id."""
        return await asyncio.to_thread(self._commit_merge, message, conflicted)

    async def amend_merge(self, message: str, files: Sequence[str]) -> str:
        """Replace the head merge commit with the updated resolution."""
        return await asyncio.to_thread(self._amend_merge, message, files)

    async def merge_diff(self, sha: str, files: Sequence[str]) -> str:
        """The changes in these paths against the merge commit's first parent."""
        return await asyncio.to_thread(self._merge_diff, sha, frozenset(files))

    async def unpublished_merges(
        self, sha: str, branch: str, *, include_head: bool = False
    ) -> list[str]:
        """The first-parent merges carried by this commit that origin does not have."""
        return await asyncio.to_thread(self._unpublished_merges, sha, branch, include_head)

    async def message(self, sha: str) -> str:
        """Read a commit's full message."""
        return await asyncio.to_thread(self._message, sha)

    async def push(self, branch: str, *, sha: str | None = None) -> None:
        """Push the branch tip or the given commit to origin without force."""
        await asyncio.to_thread(self._push, branch, sha)

    async def since(self, base: str) -> list[CommitInfo]:
        """The commits on the worktree's branch after `base`, oldest first."""
        return await asyncio.to_thread(self._since, base)

    async def diff_since(self, base: str) -> str:
        """The changes the branch has made since `base`, as a unified diff."""
        return await asyncio.to_thread(self._diff_since, base)

    async def diff_of(self, shas: Sequence[str]) -> str:
        """The changes of each of these commits against its first parent, in the order given."""
        return await asyncio.to_thread(self._diff_of, shas)

    async def files_since(self, base: str, others: frozenset[str]) -> frozenset[str]:
        """The paths touched by the commits since `base` that are not in `others`, with every name
        a later commit of any of them renames those paths to."""
        return await asyncio.to_thread(self._files_since, base, others)

    async def unit_range(self, base: str, number: int | None) -> tuple[str, frozenset[str]]:
        """Where unit `number`'s commits start among those `origin/<base>` does not have: the
        commit before the first of them, and the commits after it that are not the unit's (merges,
        and those tagged for another ticket). With no `number`, every commit but a merge is the
        unit's. With no commit of the unit, the start is the head."""
        return await asyncio.to_thread(self._unit_range, base, number)

    async def published(self, branch: str, base: str) -> str:
        """The last commit of the branch that origin has: `origin/<branch>`, or where the branch
        left `origin/<base>` when origin has no such branch."""
        return await asyncio.to_thread(self._published, branch, base)

    async def last_unit(
        self, branch: str, base: str, path: str, line: int | None, units: Sequence[int]
    ) -> int | None:
        """Find the batch unit that last changed the line, or the file if the line has none."""
        return await asyncio.to_thread(self._last_unit, branch, base, path, line, units)

    async def removed_review_lines(
        self, branch: str, base: str, anchors: set[tuple[str, int]]
    ) -> set[tuple[str, int]]:
        """Find requested lines that can only be anchored on the left of the pull request diff."""
        return await asyncio.to_thread(self._removed_review_lines, branch, base, anchors)

    async def is_ancestor(self, base: str) -> bool:
        """Whether `base` is still part of the branch: false when the history before it was
        rewritten (a reset, a rebase)."""
        return await asyncio.to_thread(self._is_ancestor, base)

    async def merge(self, base: str) -> list[str]:
        """Merge origin's base into the worktree without committing and list conflicted paths."""
        return await asyncio.to_thread(self._merge, base)

    async def merged_base(self, base: str) -> str | None:
        """The head merge commit if its second parent is the current origin base."""
        return await asyncio.to_thread(self._merged_base, base)

    async def sides(
        self, base: str, files: Sequence[str], merge: str | None = None
    ) -> tuple[list[SideCommit], list[SideCommit]]:
        """The commits unique to each side, restricted to these paths."""
        return await asyncio.to_thread(self._sides, base, frozenset(files), merge)

    def writable_git_paths(self, branch: str) -> tuple[Path, ...]:
        """The folders of Git's data that a commit on `branch` in this worktree has to write to.

        A worktree's own Git data and the objects and branch refs it shares live outside its
        folder, so a sandbox that only lets an agent write in the worktree refuses to commit. These
        are the narrowest folders that let it commit; they let it move the other branches of the
        same kind too, which Fugue's checks of what it committed would catch only on this one."""
        gitdir, common = self.git_dirs()
        parent = Path(branch).parent
        return (
            gitdir,
            common / "objects",
            common / "refs" / "heads" / parent,
            common / "logs" / "refs" / "heads" / parent,
        )

    def git_dirs(self) -> tuple[Path, Path]:
        """The worktree's Git directory and the repository's shared Git directory."""
        gitdir = Path(self._open().path).resolve()
        marker = gitdir / "commondir"
        common = (
            (gitdir / marker.read_text(encoding="utf-8").strip()).resolve()
            if marker.is_file()
            else gitdir
        )
        return gitdir, common

    async def head(self) -> str:
        """The id of the commit the worktree is on."""
        return await asyncio.to_thread(lambda: str(self._open().head.target))

    # ----- blocking work, run off the event loop -----

    def _open(self) -> pygit2.Repository:
        return pygit2.Repository(str(self._path))

    def _merge(self, base: str) -> list[str]:
        repo = self._open()
        if repo.state() != pygit2.enums.RepositoryState.NONE:
            raise RepositoryError(f"{self._path} already has a Git operation in progress")
        try:
            target = repo.lookup_reference(f"refs/remotes/origin/{base}").peel(pygit2.Commit)
            # Repository.merge does not expose the checkout strategy.
            if any(
                status & pygit2.enums.FileStatus.IGNORED
                for status in repo.status(ignored=True).values()
            ):
                preview = repo.merge_commits(repo.head.peel(pygit2.Commit), target)
                repo.checkout_index(  # type: ignore[no-untyped-call]
                    preview,
                    strategy=(
                        pygit2.enums.CheckoutStrategy.DRY_RUN
                        | pygit2.enums.CheckoutStrategy.RECREATE_MISSING
                        | pygit2.enums.CheckoutStrategy.DONT_OVERWRITE_IGNORED
                    ),
                )
            repo.merge(target.id)
            conflicts = repo.index.conflicts
            if conflicts is None:
                return []
            return sorted(
                {
                    next(entry.path for entry in conflict if entry is not None)
                    for conflict in conflicts
                }
            )
        except (KeyError, pygit2.GitError) as error:
            raise RepositoryError(f"could not merge origin/{base}: {error}") from error

    def _merged_base(self, base: str) -> str | None:
        repo = self._open()
        if repo.state() != pygit2.enums.RepositoryState.NONE or repo.head_is_unborn:
            return None
        head = repo.head.peel(pygit2.Commit)
        base_ref = repo.references.get(f"refs/remotes/origin/{base}")
        if (
            base_ref is not None
            and len(head.parent_ids) == 2
            and head.parent_ids[1] == base_ref.target
        ):
            return str(head.id)
        return None

    def _sides(
        self, base: str, files: frozenset[str], merge: str | None
    ) -> tuple[list[SideCommit], list[SideCommit]]:
        repo = self._open()
        if merge is not None:
            commit = repo[merge].peel(pygit2.Commit)
            ours, theirs = commit.parent_ids[:2]
        else:
            ours = repo.head.peel(pygit2.Commit).id
            merge_heads = repo.listall_mergeheads()
            theirs = (
                merge_heads[0]
                if merge_heads
                else repo.lookup_reference(f"refs/remotes/origin/{base}").peel(pygit2.Commit).id
            )
        if repo.merge_base(ours, theirs) is None:
            raise RepositoryError(
                f"{repo.head.shorthand} has no history in common with origin/{base}"
            )
        return (
            self._side_commits(repo, ours, theirs, files),
            self._side_commits(repo, theirs, ours, files),
        )

    def _merge_diff(self, sha: str, files: frozenset[str]) -> str:
        repo = self._open()
        commit = repo[sha].peel(pygit2.Commit)
        return "".join(self._patches_for_paths(repo.diff(commit.parents[0], commit), files))

    def _unpublished_merges(self, sha: str, branch: str, include_head: bool) -> list[str]:
        repo = self._open()
        commit = repo[sha].peel(pygit2.Commit)
        tip = commit.id if include_head else commit.parent_ids[0]
        walker = repo.walk(tip, pygit2.enums.SortMode.TOPOLOGICAL)
        walker.simplify_first_parent()
        walker.hide(repo.lookup_reference(f"refs/remotes/origin/{branch}").target)
        merges = [str(merge.id) for merge in walker if len(merge.parent_ids) == 2]
        return list(reversed(merges))

    @staticmethod
    def _patches_for_paths(diff: pygit2.Diff, files: frozenset[str]) -> list[str]:
        patches = []
        for index, delta in enumerate(diff.deltas):
            if delta.old_file.path not in files and delta.new_file.path not in files:
                continue
            patch = diff[index]
            if patch is not None:
                patches.append(patch.text or "")
        return patches

    @staticmethod
    def _side_commits(
        repo: pygit2.Repository, tip: pygit2.Oid, opposite: pygit2.Oid, files: frozenset[str]
    ) -> list[SideCommit]:
        walker = repo.walk(tip, pygit2.enums.SortMode.TOPOLOGICAL | pygit2.enums.SortMode.REVERSE)
        walker.hide(opposite)
        found = []
        for commit in walker:
            parents = commit.parents
            diff = repo.diff(parents[0], commit) if parents else commit.tree.diff_to_tree(swap=True)
            patches = Commits._patches_for_paths(diff, files)
            if patches:
                subject, _, body = commit.message.partition("\n")
                found.append(
                    SideCommit(
                        sha=str(commit.id),
                        subject=subject,
                        body=body.strip(),
                        diff="".join(patches),
                    )
                )
        return found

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

    def _diff_of(self, shas: Sequence[str]) -> str:
        repo = self._open()
        patches: list[str] = []
        for sha in shas:
            commit = repo.get(pygit2.Oid(hex=sha))
            if not isinstance(commit, pygit2.Commit):
                raise RepositoryError(f"{sha} is not a commit")
            patches.append(repo.diff(commit.parents[0], commit).patch or "")
        return "".join(patches)

    def _files_since(self, base: str, others: frozenset[str]) -> frozenset[str]:
        repo = self._open()
        paths: set[str] = set()
        for found in self._since(base):
            commit = repo.get(pygit2.Oid(hex=found.sha))
            if not isinstance(commit, pygit2.Commit):
                raise RepositoryError(f"{found.sha} is not a commit")
            diff = repo.diff(commit.parents[0], commit)
            diff.find_similar()
            for delta in diff.deltas:
                old, new = delta.old_file.path, delta.new_file.path
                if found.sha not in others:
                    paths.update((old, new))
                elif old in paths:
                    paths.add(new)
        return frozenset(paths)

    def _unit_range(self, base: str, number: int | None) -> tuple[str, frozenset[str]]:
        repo = self._open()
        walker = repo.walk(
            repo.head.target,
            pygit2.enums.SortMode.TOPOLOGICAL | pygit2.enums.SortMode.REVERSE,
        )
        walker.hide(repo.lookup_reference(f"refs/remotes/origin/{base}").target)
        own = []
        for commit in walker:
            tag = UNIT_TAG.match(commit.message)
            other = number is not None and tag is not None and int(tag[1]) != number
            if len(commit.parents) == 1 and not other:
                own.append(commit)
        if not own:
            return str(repo.head.target), frozenset()
        start = str(own[0].parent_ids[0])
        mine = {str(commit.id) for commit in own}
        return start, frozenset(c.sha for c in self._since(start) if c.sha not in mine)

    def _published(self, branch: str, base: str) -> str:
        repo = self._open()
        name = f"refs/remotes/origin/{branch}"
        if name in repo.references:
            return str(repo.lookup_reference(name).target)
        target = repo.lookup_reference(f"refs/remotes/origin/{base}").target
        ancestor = repo.merge_base(repo.head.target, target)
        if ancestor is None:
            raise RepositoryError(f"{branch} has no history in common with origin/{base}")
        return str(ancestor)

    def _last_unit(
        self, branch: str, base: str, path: str, line: int | None, units: Sequence[int]
    ) -> int | None:
        repo = self._open()
        head = repo.lookup_reference(f"refs/heads/{branch}").target
        walker = repo.walk(head, pygit2.enums.SortMode.TOPOLOGICAL | pygit2.enums.SortMode.TIME)
        walker.hide(repo.lookup_reference(f"refs/remotes/origin/{base}").target)
        batch = {}
        for commit in walker:
            tag = UNIT_TAG.match(commit.message)
            if len(commit.parent_ids) == 1 and tag and (unit := int(tag[1])) in units:
                batch[commit.id] = (unit, commit)

        if line is not None and line > 0:
            try:
                hunk = repo.blame(path, newest_commit=head).for_line(line)
            except (KeyError, IndexError, pygit2.GitError):
                pass
            else:
                if hunk.final_commit_id in batch:
                    return batch[hunk.final_commit_id][0]

        for unit, commit in batch.values():
            diff = repo.diff(commit.parents[0], commit)
            if any(path in (delta.old_file.path, delta.new_file.path) for delta in diff.deltas):
                return unit
        return None

    def _removed_review_lines(
        self, branch: str, base: str, anchors: set[tuple[str, int]]
    ) -> set[tuple[str, int]]:
        repo = self._open()
        head = repo.lookup_reference(f"refs/heads/{branch}").peel(pygit2.Commit)
        target = repo.lookup_reference(f"refs/remotes/origin/{base}").target
        ancestor = repo.merge_base(head.id, target)
        if ancestor is None:
            return set()
        diff = repo.diff(ancestor, head)
        diff.find_similar()
        paths = {path for path, _ in anchors}
        removed: set[tuple[str, int]] = set()
        right: set[tuple[str, int]] = set()
        for index, delta in enumerate(diff.deltas):
            path = delta.new_file.path
            if path not in paths or (patch := diff[index]) is None:
                continue
            for hunk in patch.hunks:
                for line in hunk.lines:
                    if line.origin == "-":
                        removed.add((path, line.old_lineno))
                    elif line.new_lineno > 0:
                        right.add((path, line.new_lineno))
        return (anchors & removed) - right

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
        parents = [] if repo.head_is_unborn else [repo.head.target]
        index = repo.index
        for path, flags in status.items():
            if flags & (pygit2.enums.FileStatus.WT_DELETED | pygit2.enums.FileStatus.INDEX_DELETED):
                index.remove(path)
        index.add_all()
        return self._commit_index(repo, index, message, parents)

    def _commit_merge(self, message: str, conflicted: Sequence[str]) -> str:
        repo = self._open()
        if repo.state() != pygit2.enums.RepositoryState.MERGE:
            raise RepositoryError(f"{self._path} has no merge in progress")
        parents = [repo.head.target, *repo.listall_mergeheads()]
        try:
            index = repo.index
            for path in conflicted:
                file = self._path / path
                if (
                    not file.is_symlink()
                    and file.is_file()
                    and self._has_new_conflict_markers(repo, parents, path, file.read_bytes())
                ):
                    raise RepositoryError(f"unresolved conflict markers in {path}")
                if file.is_symlink() or file.exists():
                    index.add(path)
                else:
                    conflicts = index.conflicts
                    if conflicts is not None and path in conflicts:
                        del conflicts[path]
                    if path in index:
                        index.remove(path)
            sha = self._commit_index(repo, index, message, parents)
            repo.state_cleanup()
        except (pygit2.GitError, OSError) as error:
            raise RepositoryError(f"could not commit the merge in {self._path}: {error}") from error
        return sha

    def _amend_merge(self, message: str, files: Sequence[str]) -> str:
        repo = self._open()
        if repo.state() == pygit2.enums.RepositoryState.MERGE:
            raise RepositoryError(f"{self._path} already has a merge in progress")
        head = repo.head
        parents = head.peel(pygit2.Commit).parent_ids
        if len(parents) < 2:
            raise RepositoryError(f"{self._path} does not have a merge commit at HEAD")
        try:
            index = repo.index
            for path in files:
                file = self._path / path
                if (
                    not file.is_symlink()
                    and file.is_file()
                    and self._has_new_conflict_markers(repo, parents, path, file.read_bytes())
                ):
                    raise RepositoryError(f"unresolved conflict markers in {path}")
                if file.is_symlink() or file.exists():
                    index.add(path)
                elif path in index:
                    index.remove(path)
            sha = self._commit_index(repo, index, message, list(parents), ref=None)
            head.set_target(pygit2.Oid(hex=sha))
        except (pygit2.GitError, OSError) as error:
            raise RepositoryError(f"could not amend the merge in {self._path}: {error}") from error
        return sha

    @staticmethod
    def _has_new_conflict_markers(
        repo: pygit2.Repository,
        parents: Sequence[pygit2.Oid | str],
        path: str,
        content: bytes,
    ) -> bool:
        markers = Counter(CONFLICT_MARKER.findall(content))
        if not markers:
            return False
        existing: Counter[bytes] = Counter()
        for parent in parents:
            tree = repo[parent].peel(pygit2.Commit).tree
            if path in tree:
                blob = repo[tree[path].id]
                if isinstance(blob, pygit2.Blob):
                    existing |= Counter(CONFLICT_MARKER.findall(blob.data))
        return not markers <= existing

    def _message(self, sha: str) -> str:
        commit = self._open().get(sha)
        if not isinstance(commit, pygit2.Commit):
            raise RepositoryError(f"{sha} is not a commit in {self._path}")
        return commit.message

    @staticmethod
    def _commit_index(
        repo: pygit2.Repository,
        index: pygit2.Index,
        message: str,
        parents: list[pygit2.Oid | str],
        *,
        ref: str | None = "HEAD",
    ) -> str:
        try:
            author = repo.default_signature
        except KeyError:
            raise RepositoryError(
                "Git has no identity to commit with: set user.name and user.email"
            ) from None
        index.write()
        tree = index.write_tree()
        return str(repo.create_commit(ref, author, author, message, tree, parents))

    def _push(self, branch: str, sha: str | None) -> None:
        repo = self._open()
        callbacks = _Rejections(self._token)
        destination = f"refs/heads/{branch}"
        refspec = f"{sha or destination}:{destination}"
        try:
            repo.remotes["origin"].push([refspec], callbacks=callbacks)
        except (pygit2.GitError, KeyError) as error:
            raise RepositoryError(f"could not push {branch}: {error}") from error
        if callbacks.refused:
            raise RepositoryError(
                f"origin refused {branch}: {'; '.join(callbacks.refused)}. "
                f"Bring the branch up to date with origin, then run again"
            )
