import asyncio
import inspect
from pathlib import Path

import pygit2
import pytest
from test_merge_base import add_commit

from fugue.core.flow import TicketContext
from fugue.core.gitops import Commits
from fugue.core.work.delivery.resolver_input import ResolverInput

OURS = "refs/heads/branch"
THEIRS = "refs/remotes/origin/develop"


@pytest.fixture
def repo(tmp_path: Path) -> pygit2.Repository:
    return pygit2.init_repository(str(tmp_path), initial_head="branch")


def gather(repo: pygit2.Repository, files: tuple[str, ...] = ("a.txt",)) -> ResolverInput:
    assert repo.workdir is not None
    return asyncio.run(ResolverInput.gather(Commits(Path(repo.workdir)), "develop", files))


@pytest.fixture
def conflict(repo: pygit2.Repository) -> pygit2.Repository:
    common = add_commit(repo, OURS, [], "Common", {"a.txt": b"common\n"})
    ours = add_commit(
        repo,
        OURS,
        [common],
        "Branch subject\n\nBranch body",
        {"a.txt": b"branch\n", "extra.txt": b"extra\n"},
    )
    add_commit(repo, OURS, [ours], "Only extra", {"extra.txt": b"updated\n"})
    add_commit(repo, THEIRS, [common], "Base subject\n\nBase body", {"a.txt": b"base\n"})
    repo.checkout(OURS)
    assert repo.workdir is not None
    assert asyncio.run(Commits(Path(repo.workdir)).merge("develop")) == ["a.txt"]
    return repo


def test_both_sides_listed(conflict: pygit2.Repository) -> None:
    result = gather(conflict)

    assert result.files == ("a.txt",)
    assert [commit.subject for commit in result.ours] == ["Branch subject"]
    assert [commit.subject for commit in result.theirs] == ["Base subject"]
    assert result.ours[0].body == "Branch body"
    assert result.theirs[0].body == "Base body"
    assert "+branch\n" in result.ours[0].diff
    assert "+base\n" in result.theirs[0].diff
    assert "-common\n" in result.ours[0].diff
    assert "-common\n" in result.theirs[0].diff
    rendered = result.render()
    assert rendered.index("# The branch") < rendered.index("# The base branch")
    assert rendered.count("```diff\n") == 2


def test_other_files_left_out(conflict: pygit2.Repository) -> None:
    rendered = gather(conflict).render()

    assert "extra.txt" not in rendered
    assert "Only extra" not in rendered


def test_uses_merge_head_after_base_advances(conflict: pygit2.Repository) -> None:
    original = gather(conflict)
    tip = conflict.lookup_reference(THEIRS).peel(pygit2.Commit)
    add_commit(conflict, THEIRS, [tip.id], "Later base commit", {"a.txt": b"later\n"})

    assert gather(conflict) == original


def test_no_ticket_text(conflict: pygit2.Repository) -> None:
    assert "ticket" not in inspect.signature(ResolverInput.gather).parameters
    rendered = gather(conflict).render()
    assert "Ticket" not in rendered


def test_added_on_both_sides(repo: pygit2.Repository) -> None:
    common = add_commit(repo, OURS, [], "Common", {})
    add_commit(repo, OURS, [common], "Added on branch", {"a.txt": b"branch\n"})
    add_commit(repo, THEIRS, [common], "Added on base", {"a.txt": b"base\n"})

    result = gather(repo)

    assert [commit.subject for commit in result.ours] == ["Added on branch"]
    assert [commit.subject for commit in result.theirs] == ["Added on base"]
    assert "+branch\n" in result.ours[0].diff
    assert "+base\n" in result.theirs[0].diff


def test_empty_side(repo: pygit2.Repository) -> None:
    common = add_commit(repo, OURS, [], "Common", {})
    add_commit(repo, OURS, [common], "Added on branch", {"a.txt": b"branch\n"})
    add_commit(repo, THEIRS, [common], "Added on base", {"b.txt": b"base\n"})

    result = gather(repo)

    assert result.theirs == ()
    assert result.render().endswith("No commits touch these files on this side")


def test_merge_commit_on_branch(repo: pygit2.Repository) -> None:
    common = add_commit(repo, OURS, [], "Common", {"a.txt": b"common\n"})
    ours = add_commit(repo, OURS, [common], "Branch", {"a.txt": b"branch\n"})
    topic = add_commit(repo, None, [common], "Topic", {"a.txt": b"topic\n"})
    merged = add_commit(repo, OURS, [ours, topic], "Changed file", {"a.txt": b"merged\n"})
    add_commit(repo, OURS, [merged, topic], "Kept file", {"extra.txt": b"extra\n"})
    add_commit(repo, THEIRS, [common], "Base", {"a.txt": b"base\n"})

    result = gather(repo)

    assert {commit.subject for commit in result.ours[:-1]} == {"Branch", "Topic"}
    merge = result.ours[-1]
    assert merge.subject == "Changed file"
    assert "-branch\n" in merge.diff
    assert "+merged\n" in merge.diff


def test_multiple_merge_bases_are_excluded_from_both_sides(repo: pygit2.Repository) -> None:
    common = add_commit(repo, OURS, [], "Common", {"a.txt": b"common\n"})
    left = add_commit(repo, OURS, [common], "Shared left", {"a.txt": b"left\n"})
    right = add_commit(repo, THEIRS, [common], "Shared right", {"a.txt": b"right\n"})
    add_commit(repo, OURS, [left, right], "Branch merge", {"a.txt": b"branch\n"})
    add_commit(repo, THEIRS, [right, left], "Base merge", {"a.txt": b"base\n"})

    result = gather(repo)

    assert [commit.subject for commit in result.ours] == ["Branch merge"]
    assert [commit.subject for commit in result.theirs] == ["Base merge"]


def test_merged_unrelated_root_is_diffed_against_empty_tree(repo: pygit2.Repository) -> None:
    common = add_commit(repo, OURS, [], "Common", {})
    topic = add_commit(
        repo, None, [], "Unrelated root", {"a.txt": b"topic\n", "extra.txt": b"extra\n"}
    )
    add_commit(repo, OURS, [common, topic], "Merged topic", {"a.txt": b"branch\n"})
    add_commit(repo, THEIRS, [common], "Base", {"a.txt": b"base\n"})

    result = gather(repo)

    assert [commit.subject for commit in result.ours] == ["Unrelated root", "Merged topic"]
    assert "+topic\n" in result.ours[0].diff
    assert "extra.txt" not in result.ours[0].diff


def test_context_rendered() -> None:
    context = TicketContext(extracts={4: "Summary\n\n1. Keep approvals."}, unreadable=(19,))
    rendered = ResolverInput(("a.txt",), (), (), context=context).render()

    assert "# Tickets you asked for" in rendered
    assert "# Ticket #4\n\nSummary\n\n1. Keep approvals." in rendered
    assert "#19 could not be read" in rendered


def test_sides_of_committed_merge(conflict: pygit2.Repository) -> None:
    assert conflict.workdir is not None
    worktree = Path(conflict.workdir)
    conflict.config["user.name"] = "Developer"
    conflict.config["user.email"] = "developer@example.com"
    (worktree / "a.txt").write_text("resolved\n")
    commits = Commits(worktree)
    sha = asyncio.run(commits.commit_merge("Resolve the conflict", ("a.txt",)))

    ours, theirs = asyncio.run(commits.sides("develop", ("a.txt",), merge=sha))

    assert [commit.subject for commit in ours] == ["Branch subject"]
    assert [commit.subject for commit in theirs] == ["Base subject"]
    assert not gather(conflict).theirs
