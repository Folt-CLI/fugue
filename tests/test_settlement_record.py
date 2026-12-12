import asyncio
from pathlib import Path

import pygit2
from test_merge_base import AUTHOR, merge, setup_origin
from test_merge_base import pull as pull

from fugue.core.gitops import Commits
from fugue.core.work.delivery.answers import AnswerSource, SettledDecision
from fugue.core.work.delivery.record import DecisionSettlement, SettlementRecord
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
