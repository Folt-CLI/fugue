import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pygit2
import pytest

from fugue.core.agents.toolsets import InlineComment, PullTools
from fugue.core.gitops import Commits, Worktree
from fugue.core.work.unit.sdk_agents import SdkUnitAgents

UNITS = (5, 6, 7)
BRANCH = "feature/batch"


def commit(repo: pygit2.Repository, path: str, content: str | None, unit: int) -> None:
    assert repo.workdir is not None
    file = Path(repo.workdir) / path
    if content is None:
        file.unlink()
        repo.index.remove(path)
    else:
        file.write_text(content, encoding="utf-8")
        repo.index.add(path)
    repo.index.write()
    author = pygit2.Signature("Developer", "developer@example.com")
    parents = [] if repo.head_is_unborn else [repo.head.target]
    repo.create_commit(
        "HEAD", author, author, f"Feature[#{unit}]: Change {path}", repo.index.write_tree(), parents
    )


@pytest.fixture
def repo(tmp_path: Path) -> pygit2.Repository:
    repo = pygit2.init_repository(str(tmp_path), initial_head=BRANCH)
    commit(repo, "outside.py", "base\n", 1)
    commit(repo, "deleted.py", "base\n", 1)
    commit(repo, "earlier.py", "base\nline two\nline three\n", 1)
    repo.references.create("refs/remotes/origin/develop", repo.head.target)
    commit(repo, "earlier.py", "earlier batch\nline two\nline three\n", 4)
    commit(repo, "a.py", "unit five\nline two\n", 5)
    commit(repo, "a.py", "unit five\nunit six\n", 6)
    commit(repo, "earlier.py", "earlier batch\nline two\nunit six\n", 6)
    return repo


def last_unit(repo: pygit2.Repository, path: str, line: int | None) -> int | None:
    assert repo.workdir is not None
    return asyncio.run(Commits(Path(repo.workdir)).last_unit(BRANCH, "develop", path, line, UNITS))


def test_last_unit_by_line(repo: pygit2.Repository) -> None:
    assert last_unit(repo, "a.py", 1) == 5
    assert last_unit(repo, "a.py", 2) == 6


def test_last_unit_by_file(repo: pygit2.Repository) -> None:
    assert last_unit(repo, "earlier.py", 1) == 6
    assert last_unit(repo, "earlier.py", None) == 6


def test_last_unit_outside(repo: pygit2.Repository) -> None:
    assert last_unit(repo, "outside.py", 1) is None


def test_last_unit_missing_line(repo: pygit2.Repository) -> None:
    assert last_unit(repo, "a.py", 9) == 6
    commit(repo, "a.py", None, 7)
    assert last_unit(repo, "a.py", 1) == 7


@pytest.fixture
def review(repo: pygit2.Repository) -> tuple[PullTools, MagicMock]:
    assert repo.workdir is not None
    github = MagicMock()
    github.repository.root = Path(repo.workdir)
    github.pr.get = AsyncMock(return_value=SimpleNamespace(head=BRANCH, base="develop"))
    github.review.submit = AsyncMock()
    return PullTools(github, 9, reviewer=True, units=UNITS), github


def finding(path: str = "a.py", line: int = 2, unit: int | None = None) -> InlineComment:
    return InlineComment(path=path, line=line, unit=unit, body="Finding")


def submit(tools: PullTools, *comments: InlineComment) -> str:
    return asyncio.run(tools.submit_review("request_changes", "Findings", list(comments)))


def test_submit_assigns_unit(review: tuple[PullTools, MagicMock]) -> None:
    tools, github = review
    submit(tools, finding(), finding(line=1))
    github.pr.get.assert_awaited_once_with(9)
    posted = github.review.submit.await_args.kwargs["comments"]
    assert [comment.body for comment in posted] == [
        "**Blocking** (#6): Finding",
        "**Blocking** (#5): Finding",
    ]
    assert [comment.side for comment in posted] == ["RIGHT", "RIGHT"]


@pytest.mark.parametrize("unit", [None, 7])
def test_submit_deleted_file_on_left(
    repo: pygit2.Repository, review: tuple[PullTools, MagicMock], unit: int | None
) -> None:
    commit(repo, "deleted.py", None, 7)
    tools, github = review

    submit(tools, finding("deleted.py", 1, unit))

    (posted,) = github.review.submit.await_args.kwargs["comments"]
    assert (posted.path, posted.line, posted.side, posted.body) == (
        "deleted.py",
        1,
        "LEFT",
        "**Blocking** (#7): Finding",
    )


def test_submit_deleted_line_on_left(
    repo: pygit2.Repository, review: tuple[PullTools, MagicMock]
) -> None:
    commit(repo, "earlier.py", "earlier batch\nline two\n", 7)
    tools, github = review

    submit(tools, finding("earlier.py", 3))

    (posted,) = github.review.submit.await_args.kwargs["comments"]
    assert (posted.line, posted.side, posted.body) == (3, "LEFT", "**Blocking** (#7): Finding")


def test_submit_outside_refused(review: tuple[PullTools, MagicMock]) -> None:
    tools, github = review
    with pytest.raises(ValueError, match=r"outside\.py:1.*Outside the change"):
        submit(tools, finding(), finding("outside.py", 1), finding(line=1))
    github.review.submit.assert_not_awaited()
    submit(tools, finding(), finding(line=1))
    assert len(github.review.submit.await_args.kwargs["comments"]) == 2


def test_submit_unit_outside_batch(review: tuple[PullTools, MagicMock]) -> None:
    tools, github = review
    submit(tools, finding(unit=402))
    (posted,) = github.review.submit.await_args.kwargs["comments"]
    assert posted.body == "**Blocking** (#6): Finding"


@pytest.mark.parametrize("marker", ["#5, #7", "#402, #7", "#7, #5"])
def test_several_units_latest(review: tuple[PullTools, MagicMock], marker: str) -> None:
    tools, github = review
    submit(tools, InlineComment(path="a.py", line=1, body=f"**Blocking** ({marker}): x"))
    (posted,) = github.review.submit.await_args.kwargs["comments"]
    assert posted.body == "**Blocking** (#7): x"


@pytest.mark.parametrize(
    ("unit", "marker", "expected"),
    [(5, "#5, #7", 7), (7, "#5", 7), (402, "#6", 6), (6, "#402", 6)],
)
def test_field_and_marker_use_batch_order(
    review: tuple[PullTools, MagicMock], unit: int, marker: str, expected: int
) -> None:
    tools, github = review
    submit(tools, InlineComment(path="a.py", line=1, unit=unit, body=f"**Blocking** ({marker}): x"))
    (posted,) = github.review.submit.await_args.kwargs["comments"]
    assert posted.body == f"**Blocking** (#{expected}): x"


def test_non_blocking_several_units() -> None:
    answer = "## Non-blocking\n\n- **Gap** (#5, #7) `a.py:1`: x"
    assert SdkUnitAgents._non_blocking(answer, UNITS) == ("**Gap** (#7) `a.py:1`: x",)


def test_non_blocking_falls_back_to_history(repo: pygit2.Repository) -> None:
    assert repo.workdir is not None
    worktree = Worktree(
        path=Path(repo.workdir), branch=BRANCH, base="develop", new_branch=True, reused=False
    )
    pull = MagicMock(base="develop")
    answer = (
        "## Non-blocking\n"
        "- **Nit** `a.py:1`: line\n"
        "- **Gap** (#402) `earlier.py`: file\n"
        "- **Nit** `outside.py:1`: outside"
    )
    findings = SdkUnitAgents._non_blocking(answer, UNITS)

    assert asyncio.run(SdkUnitAgents._assign_non_blocking(findings, worktree, pull, UNITS)) == (
        "**Nit** (#5) `a.py:1`: line",
        "**Gap** (#6) `earlier.py`: file",
        "**Nit** `outside.py:1`: outside",
    )
