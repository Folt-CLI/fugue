import asyncio
from pathlib import Path

import pygit2
import pytest
from test_merge_base import AUTHOR, merge, setup_origin
from test_merge_base import pull as pull

from fugue.core.gitops import Commits
from fugue.core.work.delivery.answers import AnswerSource, SettledDecision
from fugue.core.work.delivery.record import DecisionSettlement, SettlementRecord
from fugue.errors import RepositoryError
from fugue.models import PullRequest


def test_record_has_entry_per_conflicted_file() -> None:
    record = SettlementRecord.build(
        ("a.txt", "folder/b.txt"), "- `a.txt`: Kept ours.\n- Checks passed.", (), ()
    )
    assert record.files == (
        ("a.txt", "Kept ours."),
        ("folder/b.txt", "the resolver gave no description"),
    )
    assert record.render() == (
        "Settlement record\n\n"
        "File: a.txt\n  How: Kept ours.\n\n"
        "File: folder/b.txt\n  How: the resolver gave no description"
    )
    assert SettlementRecord.parse(record.render()) == record


def test_record_preserves_file_paths() -> None:
    path = "docs/Release  Notes.md"
    multiline = "docs/Release\\nDraft\nNext\rLine.md"
    record = SettlementRecord.build((path, multiline), f"- {path}: Kept ours.", (), ())

    assert record.render() == (
        "Settlement record\n\n"
        "File: docs/Release  Notes.md\n  How: Kept ours.\n\n"
        "File: docs/Release\\\\nDraft\\nNext\\rLine.md\n"
        "  How: the resolver gave no description"
    )
    assert SettlementRecord.parse(record.render()) == record
    assert tuple(path for path, _ in record.files) == (path, multiline)


def test_record_values_stay_on_one_line() -> None:
    ticket = SettledDecision(
        question="Which\n\n version?",
        source=AnswerSource.TICKET,
        answer="2",
        choice="The\n base",
        ticket=5,
        quote="Use    base.\n\nKeep going.",
    )
    developer = SettledDecision(
        question="Keep\n logs?",
        source=AnswerSource.DEVELOPER,
        answer="Keep\n one.",
    )
    record = SettlementRecord.build((), "", (ticket, developer), (7, 8))
    assert record.render() == (
        "Settlement record\n\n"
        "Decision: Which version?\n  Answered by: ticket #5\n"
        "  Settled: The base\n  Quote: Use base. Keep going.\n\n"
        "Decision: Keep logs?\n  Answered by: the developer\n  Settled: Keep one.\n\n"
        "Skipped parent: #7\n\nSkipped parent: #8"
    )
    assert SettlementRecord.parse(record.render()) == record


def test_record_reads_back_from_commit(tmp_path: Path, pull: PullRequest) -> None:
    main = tmp_path / "main"
    setup_origin(tmp_path / "origin", main, pull.head)
    result = merge(main, pull)
    worktree = result.worktree.path
    repo = pygit2.Repository(str(worktree))
    repo.config["user.name"] = AUTHOR.name
    repo.config["user.email"] = AUTHOR.email
    (worktree / "a.txt").write_text("resolved\n")
    record = SettlementRecord(
        files=(("a.txt", "Kept both sides."),),
        decisions=(
            DecisionSettlement("Keep both?", AnswerSource.TICKET, "Yes", 5, "Keep both."),
            DecisionSettlement("Keep logs?", AnswerSource.DEVELOPER, "Yes"),
        ),
        skipped=(7,),
    )
    commits = Commits(worktree)
    message = f"Task[#1]: Merge develop into task/1\n\nSummary: Merge develop.\n\n{record.render()}"
    sha = asyncio.run(commits.commit_merge(message, result.conflicted))

    assert SettlementRecord.parse(asyncio.run(commits.message(sha))) == record


@pytest.fixture
def committed_merge(tmp_path: Path, pull: PullRequest) -> pygit2.Repository:
    main = tmp_path / "main"
    setup_origin(tmp_path / "origin", main, pull.head)
    result = merge(main, pull)
    worktree = result.worktree.path
    repo = pygit2.Repository(str(worktree))
    repo.config["user.name"] = AUTHOR.name
    repo.config["user.email"] = AUTHOR.email
    (worktree / "a.txt").write_text("resolved\n")
    asyncio.run(Commits(worktree).commit_merge("Resolve the conflict", result.conflicted))
    return repo


def test_amend_merge_keeps_two_parents(committed_merge: pygit2.Repository) -> None:
    repo = committed_merge
    assert repo.workdir is not None
    worktree = Path(repo.workdir)
    old = repo.head.peel(pygit2.Commit)
    (worktree / "a.txt").write_text("fixed\n")
    (worktree / "unrelated.txt").write_text("unrelated\n")

    sha = asyncio.run(Commits(worktree).amend_merge("Fix the resolution", ("a.txt",)))

    head = repo.head.peel(pygit2.Commit)
    assert str(head.id) == sha
    assert head.parent_ids == old.parent_ids
    assert head.message == "Fix the resolution"
    assert head.tree["a.txt"].id != old.tree["a.txt"].id
    assert "unrelated.txt" not in head.tree


def test_amend_merge_rejects_markers(committed_merge: pygit2.Repository) -> None:
    repo = committed_merge
    assert repo.workdir is not None
    worktree = Path(repo.workdir)
    old = repo.head.target
    (worktree / "a.txt").write_text("<<<<<<< HEAD\n")

    with pytest.raises(RepositoryError, match="unresolved conflict markers"):
        asyncio.run(Commits(worktree).amend_merge("Fix the resolution", ("a.txt",)))

    assert repo.head.target == old


def test_approval_lines_escape() -> None:
    record = SettlementRecord(
        files=(
            ("docs/[draft]*.md", "Kept `base`."),
            ("docs/Line\nNext\rEnd.md", "Kept ours."),
            (r"docs/Line\nNext\rEnd.md", "Kept theirs."),
        ),
        decisions=(
            DecisionSettlement("*Which?*", AnswerSource.TICKET, "[A]", 1, "Use `base`."),
            DecisionSettlement("What next?", AnswerSource.DEVELOPER, "*Wait*"),
        ),
        skipped=(7,),
    )

    assert record.approval_lines() == [
        "**Conflict resolution**",
        "",
        r"- docs\/\[draft\]\*\.md — Kept \`base\`\.",
        r"- docs\/Line\\nNext\\rEnd\.md — Kept ours\.",
        r"- docs\/Line\\\\nNext\\\\rEnd\.md — Kept theirs\.",
        r"- \*Which\?\* — \[A\] — ticket #1, quote: “Use \`base\`\.”",
        r"- What next\? — \*Wait\* — answered by the developer",
        "- Parent #7 could not be read",
    ]


@pytest.mark.parametrize(
    ("separator", "escaped"),
    [
        ("\v", r"\v"),
        ("\f", r"\f"),
        ("\x1c", r"\x1c"),
        ("\x1d", r"\x1d"),
        ("\x1e", r"\x1e"),
        ("\x85", r"\x85"),
        ("\u2028", r"\u2028"),
        ("\u2029", r"\u2029"),
    ],
)
def test_approval_preserves_path_line_separators(separator: str, escaped: str) -> None:
    record = SettlementRecord(
        files=((f"before{separator}after", "Kept ours"), (f"before{escaped}after", "Kept ours")),
        decisions=(),
        skipped=(),
    )
    parsed = SettlementRecord.parse(record.render())
    assert parsed == record
    assert parsed.approval_lines()[2:] == [
        rf"- before\{escaped}after — Kept ours",
        rf"- before\\\{escaped}after — Kept ours",
    ]
