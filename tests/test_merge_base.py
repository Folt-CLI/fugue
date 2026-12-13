import asyncio
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pygit2
import pytest

from fugue.core.flow import BaseMerge, MergeBase
from fugue.core.gitops import Commits, Repository, Worktrees
from fugue.core.reporting import SilentReporter
from fugue.errors import RepositoryError
from fugue.models import PullRequest, Ticket

AUTHOR = pygit2.Signature("Test", "test@example.com")


def add_commit(
    repo: pygit2.Repository,
    ref: str | None,
    parents: list[pygit2.Oid],
    message: str,
    files: dict[str, bytes],
) -> pygit2.Oid:
    tree = (
        repo.TreeBuilder(repo[parents[0]].peel(pygit2.Commit).tree)
        if parents
        else repo.TreeBuilder()
    )
    for path, content in files.items():
        tree.insert(path, repo.create_blob(content), pygit2.enums.FileMode.BLOB)
    return repo.create_commit(ref, AUTHOR, AUTHOR, message, tree.write(), parents)


def setup_origin(
    folder: Path, main: Path, branch: str, *, conflict: bool = True, prefix: bytes = b""
) -> tuple[pygit2.Oid, pygit2.Oid]:
    origin = pygit2.init_repository(str(folder), bare=True, initial_head="develop")
    common = add_commit(origin, "refs/heads/develop", [], "Common", {"a.txt": prefix + b"common\n"})
    ours = add_commit(
        origin, f"refs/heads/{branch}", [common], "Ours", {"a.txt": prefix + b"ours\n"}
    )
    path = "a.txt" if conflict else "extra.txt"
    theirs = add_commit(
        origin, "refs/heads/develop", [common], "Theirs", {path: prefix + b"theirs\n"}
    )
    if (main / ".git").is_dir():
        pygit2.Repository(str(main)).remotes.create("origin", origin.path)
    else:
        pygit2.clone_repository(origin.path, str(main))
    return ours, theirs


@pytest.fixture
def pull() -> PullRequest:
    return PullRequest(
        number=2,
        title="Deliver the ticket",
        state="open",
        head="task/1-previous-title",
        base="develop",
        sha="a" * 40,
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        url="https://github.com/o/r/pull/2",
    )


def merge(main: Path, pull: PullRequest) -> BaseMerge:
    github = MagicMock()
    github.repository = Repository(root=main, owner="o", name="r")
    github.config.token.get_secret_value.return_value = ""
    ticket = Ticket(
        number=1,
        title="Title",
        issue_type="Task",
        state="open",
        updated_at=pull.updated_at,
        url="https://github.com/o/r/issues/1",
    )
    return asyncio.run(
        MergeBase(github, SilentReporter()).perform(
            ticket, pull, base="develop", root=None, slug_length=40
        )
    )


def test_conflict_is_merged_and_listed(tmp_path: Path, pull: PullRequest) -> None:
    main = tmp_path / "main"
    _, theirs = setup_origin(tmp_path / "origin", main, pull.head)

    result = merge(main, pull)

    assert result.conflicted == ("a.txt",)
    repo = pygit2.Repository(str(result.worktree.path))
    assert repo.listall_mergeheads() == [theirs]


def test_history_is_unchanged(tmp_path: Path, pull: PullRequest) -> None:
    main = tmp_path / "main"
    ours, _ = setup_origin(tmp_path / "origin", main, pull.head)

    result = merge(main, pull)

    assert asyncio.run(Commits(result.worktree.path).head()) == str(ours)


def test_clean_merge_lists_nothing(tmp_path: Path, pull: PullRequest) -> None:
    main = tmp_path / "main"
    _, theirs = setup_origin(tmp_path / "origin", main, pull.head, conflict=False)

    result = merge(main, pull)

    assert result.conflicted == ()
    repo = pygit2.Repository(str(result.worktree.path))
    assert repo.listall_mergeheads() == [theirs]


def test_refuses_second_merge(tmp_path: Path, pull: PullRequest) -> None:
    main = tmp_path / "main"
    setup_origin(tmp_path / "origin", main, pull.head)
    result = merge(main, pull)

    with pytest.raises(RepositoryError, match="operation in progress"):
        asyncio.run(Commits(result.worktree.path).merge(pull.base))
    with pytest.raises(RepositoryError, match="has uncommitted changes"):
        merge(main, pull)


def test_uses_pull_head(tmp_path: Path, pull: PullRequest) -> None:
    main = tmp_path / "main"
    setup_origin(tmp_path / "origin", main, pull.head)

    result = merge(main, pull)

    assert result.worktree.branch == pull.head
    assert pygit2.Repository(str(result.worktree.path)).head.shorthand == pull.head


def test_fast_forwards_existing_worktree_before_merge(tmp_path: Path, pull: PullRequest) -> None:
    main = tmp_path / "main"
    ours, _ = setup_origin(tmp_path / "origin", main, pull.head)

    repo = Repository(root=main, owner="o", name="r")
    worktree = asyncio.run(
        Worktrees(repo).start(pull.head, pull.base, main / ".worktrees" / pull.head)
    )
    exclude = main / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("local.txt\n")
    local = worktree.path / "local.txt"
    local.write_text("ignored local contents\n")
    origin = pygit2.Repository(str(tmp_path / "origin"))
    updated = add_commit(
        origin, f"refs/heads/{pull.head}", [ours], "Remote update", {"update.txt": b"update\n"}
    )

    result = merge(main, pull)

    assert result.worktree.path == worktree.path
    assert result.conflicted == ("a.txt",)
    assert asyncio.run(Commits(worktree.path).head()) == str(updated)
    assert (worktree.path / "update.txt").read_text() == "update\n"
    assert local.read_text() == "ignored local contents\n"


@pytest.mark.parametrize("incoming", ["base", "head"])
@pytest.mark.parametrize("local_path", ["local.txt", "local.txt/keep.txt"])
def test_ignored_file_is_preserved(
    tmp_path: Path, pull: PullRequest, incoming: str, local_path: str
) -> None:
    main = tmp_path / "main"
    ours, theirs = setup_origin(tmp_path / "origin", main, pull.head)
    repo = Repository(root=main, owner="o", name="r")
    worktree = asyncio.run(
        Worktrees(repo).start(pull.head, pull.base, main / ".worktrees" / pull.head)
    )
    exclude = main / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("local.txt\n")
    local = worktree.path / local_path
    local.parent.mkdir(exist_ok=True)
    local.write_text("ignored local contents\n")
    inside = pygit2.Repository(str(worktree.path))
    assert not inside.status()

    branch, parent = (pull.base, theirs) if incoming == "base" else (pull.head, ours)
    origin = pygit2.Repository(str(tmp_path / "origin"))
    add_commit(
        origin, f"refs/heads/{branch}", [parent], "Track local.txt", {"local.txt": b"incoming\n"}
    )

    with pytest.raises(RepositoryError, match="conflict"):
        merge(main, pull)

    assert local.read_text() == "ignored local contents\n"
    assert inside.head.target == ours
    assert inside.state() == pygit2.enums.RepositoryState.NONE
    assert not inside.status()


@pytest.mark.parametrize("resolution", ["resolved\n", "ours\n", None])
def test_commit_merge_has_two_parents(
    tmp_path: Path, pull: PullRequest, resolution: str | None
) -> None:
    main = tmp_path / "main"
    ours, theirs = setup_origin(tmp_path / "origin", main, pull.head)
    result = merge(main, pull)
    path = result.worktree.path
    repo = pygit2.Repository(str(path))
    repo.config["user.name"] = AUTHOR.name
    repo.config["user.email"] = AUTHOR.email
    if resolution is None:
        (path / "a.txt").unlink()
    else:
        (path / "a.txt").write_text(resolution)
    if resolution == "ours\n":
        repo.index.add("a.txt")
        repo.index.write()
        assert not repo.status()

    sha = asyncio.run(Commits(path).commit_merge("Merge the base", result.conflicted))

    commit = repo.head.peel(pygit2.Commit)
    assert str(commit.id) == sha
    assert commit.parent_ids == [ours, theirs]
    assert repo.state() == pygit2.enums.RepositoryState.NONE
    assert not repo.status()
    if resolution is None:
        assert "a.txt" not in commit.tree
    else:
        assert commit.tree["a.txt"].peel(pygit2.Blob).data == resolution.encode()


def test_commit_merge_without_merge_in_progress(tmp_path: Path, pull: PullRequest) -> None:
    main = tmp_path / "main"
    setup_origin(tmp_path / "origin", main, pull.head)
    with pytest.raises(RepositoryError, match="no merge in progress"):
        asyncio.run(Commits(main).commit_merge("Merge the base", ()))


def test_commit_merge_preserves_literal_conflict_marker(tmp_path: Path, pull: PullRequest) -> None:
    example = b"```text\n<<<<<<< HEAD\n```\n\n"
    main = tmp_path / "main"
    ours, theirs = setup_origin(tmp_path / "origin", main, pull.head, prefix=example)
    result = merge(main, pull)
    path = result.worktree.path
    repo = pygit2.Repository(str(path))
    repo.config["user.name"] = AUTHOR.name
    repo.config["user.email"] = AUTHOR.email
    commits = Commits(path)

    with pytest.raises(RepositoryError, match=r"unresolved conflict markers in a\.txt"):
        asyncio.run(commits.commit_merge("Merge the base", result.conflicted))

    assert repo.state() == pygit2.enums.RepositoryState.MERGE
    resolution = example + b"ours\n"
    (path / "a.txt").write_bytes(resolution)
    sha = asyncio.run(commits.commit_merge("Merge the base", result.conflicted))

    commit = repo.head.peel(pygit2.Commit)
    assert str(commit.id) == sha
    assert commit.parent_ids == [ours, theirs]
    assert commit.tree["a.txt"].peel(pygit2.Blob).data == resolution


def test_commit_merge_preserves_staged_base_changes(tmp_path: Path, pull: PullRequest) -> None:
    main = tmp_path / "main"
    _, theirs = setup_origin(tmp_path / "origin", main, pull.head)
    origin = pygit2.Repository(str(tmp_path / "origin"))
    add_commit(
        origin, "refs/heads/develop", [theirs], "Add base file", {"extra.txt": b"from base\n"}
    )
    result = merge(main, pull)
    path = result.worktree.path
    repo = pygit2.Repository(str(path))
    repo.config["user.name"] = AUTHOR.name
    repo.config["user.email"] = AUTHOR.email
    (path / "a.txt").write_text("resolved\n")
    (path / "extra.txt").write_text("local edit\n")

    asyncio.run(Commits(path).commit_merge("Merge the base", result.conflicted))

    commit = repo.head.peel(pygit2.Commit)
    assert commit.tree["extra.txt"].peel(pygit2.Blob).data == b"from base\n"
    assert (path / "extra.txt").read_text() == "local edit\n"


def test_merged_base_detects_unpushed_merge(tmp_path: Path, pull: PullRequest) -> None:
    main = tmp_path / "main"
    _, theirs = setup_origin(tmp_path / "origin", main, pull.head)
    result = merge(main, pull)
    worktree = result.worktree.path
    repo = pygit2.Repository(str(worktree))
    repo.config["user.name"] = AUTHOR.name
    repo.config["user.email"] = AUTHOR.email
    commits = Commits(worktree)
    assert asyncio.run(commits.merged_base(pull.base)) is None

    (worktree / "a.txt").write_text("resolved\n")
    sha = asyncio.run(commits.commit_merge("Merge develop", result.conflicted))
    assert asyncio.run(commits.merged_base(pull.base)) == sha
    assert merge(main, pull).resumed == sha

    ref = repo.references[f"refs/remotes/origin/{pull.base}"]
    add_commit(repo, ref.name, [theirs], "New base tip", {})
    assert asyncio.run(commits.merged_base(pull.base)) is None
    repo.references[ref.name].set_target(theirs)
    add_commit(repo, repo.head.name, [pygit2.Oid(hex=sha)], "Ordinary commit", {})
    assert asyncio.run(commits.merged_base(pull.base)) is None
