import asyncio
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pygit2
import pytest

from fugue.core.flow.actions.prepare_branch import PrepareBranch
from fugue.core.github import Github
from fugue.core.gitops import Repository, Worktree, Worktrees
from fugue.core.reporting import SilentReporter
from fugue.errors import RepositoryError
from fugue.models import Ticket

BRANCH = "task/1-title"
AUTHOR = pygit2.Signature("Test", "test@example.com")


def commit(repo: pygit2.Repository, ref: str, parents: list[pygit2.Oid]) -> pygit2.Oid:
    tree = repo.TreeBuilder()
    tree.insert("file", repo.create_blob(b"content\n"), pygit2.enums.FileMode.BLOB)
    return repo.create_commit(ref, AUTHOR, AUTHOR, "commit", tree.write(), parents)


@pytest.fixture
def origin(tmp_path: Path) -> pygit2.Repository:
    origin = pygit2.init_repository(str(tmp_path / "origin"), bare=True, initial_head="develop")
    commit(origin, "refs/heads/develop", [])
    return origin


@pytest.fixture
def main(tmp_path: Path, origin: pygit2.Repository) -> Path:
    path = tmp_path / "main"
    pygit2.clone_repository(origin.path, str(path))
    return path


def push_branch(origin: pygit2.Repository) -> None:
    origin.references.create(f"refs/heads/{BRANCH}", origin.references["refs/heads/develop"].target)


def linked(main: Path, path: Path, branch: str) -> Path:
    repo = pygit2.Repository(str(main))
    target = repo.create_branch(branch, repo[repo.head.target].peel(pygit2.Commit))
    path.parent.mkdir(parents=True, exist_ok=True)
    repo.add_worktree(branch.replace("/", "-"), str(path), target)
    return path


def repository(root: Path) -> Repository:
    return Repository(root=root, owner="o", name="r")


def start(root: Path, path: Path) -> Worktree:
    return asyncio.run(Worktrees(repository(root)).start(BRANCH, "develop", path))


def prepare(root: Path, worktree_root: Path | None = None) -> Worktree:
    github = MagicMock(spec=Github)
    github.repository = repository(root)
    github.config = MagicMock()
    github.config.token.get_secret_value.return_value = ""
    ticket = Ticket(
        number=1,
        title="Title",
        issue_type="Task",
        state="open",
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        url="https://github.com/o/r/issues/1",
    )
    action = PrepareBranch(github, SilentReporter())
    return asyncio.run(action.perform(ticket, base="develop", root=worktree_root))


def test_reuses_current_worktree(origin: pygit2.Repository, main: Path) -> None:
    push_branch(origin)
    current = linked(main, main / ".worktrees" / BRANCH, BRANCH)

    worktree = prepare(current)

    assert worktree.path == current
    assert worktree.reused


def test_places_under_main_checkout(main: Path) -> None:
    other = linked(main, main / ".worktrees" / "other", "other")

    worktree = prepare(other)

    assert worktree.path == main / ".worktrees" / BRANCH
    assert not worktree.reused
    assert pygit2.Repository(str(worktree.path)).head.shorthand == BRANCH


def test_refuses_main_checkout_branch(main: Path) -> None:
    other = linked(main, main / ".worktrees" / "other", "other")
    repo = pygit2.Repository(str(main))
    repo.create_branch(BRANCH, repo[repo.head.target].peel(pygit2.Commit))
    repo.checkout(f"refs/heads/{BRANCH}")

    with pytest.raises(RepositoryError) as raised:
        start(other, main / ".worktrees" / BRANCH)

    assert str(raised.value) == f"{BRANCH} is checked out in the repository itself, at {main}"


@pytest.mark.parametrize("name", ["file", "untracked"])
def test_refuses_dirty_current_worktree(origin: pygit2.Repository, main: Path, name: str) -> None:
    push_branch(origin)
    current = linked(main, main / ".worktrees" / BRANCH, BRANCH)
    (current / name).write_text("changed\n", encoding="utf-8")

    with pytest.raises(RepositoryError, match="has uncommitted changes"):
        start(current, current)

    assert (current / name).read_text(encoding="utf-8") == "changed\n"


def test_refuses_unpushed_commits(origin: pygit2.Repository, main: Path) -> None:
    push_branch(origin)
    current = linked(main, main / ".worktrees" / BRANCH, BRANCH)
    inside = pygit2.Repository(str(current))
    head = inside.create_commit(
        "HEAD",
        AUTHOR,
        AUTHOR,
        "unpushed",
        inside[inside.head.target].peel(pygit2.Tree).id,
        [inside.head.target],
    )

    with pytest.raises(RepositoryError, match="has commits that origin"):
        start(current, current)

    assert pygit2.Repository(str(current)).head.target == head


def test_relative_worktree_root(main: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    other = linked(main, main / ".worktrees" / "other", "other")
    monkeypatch.chdir(other)

    worktree = prepare(other, Path("trees"))

    assert worktree.path == main / "trees" / BRANCH
    assert worktree.path.is_dir()


def test_absolute_worktree_root(tmp_path: Path, main: Path) -> None:
    other = linked(main, main / ".worktrees" / "other", "other")

    worktree = prepare(other, tmp_path / "trees")

    assert worktree.path == tmp_path / "trees" / BRANCH
    assert worktree.path.is_dir()


def test_from_main_checkout(main: Path) -> None:
    worktree = prepare(main)

    assert worktree.path == main / ".worktrees" / BRANCH
    assert not worktree.reused
