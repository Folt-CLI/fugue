import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from io import StringIO
from unittest.mock import AsyncMock, MagicMock, call

import pytest
import typer
from rich.console import Console

from fugue.cli.reporter import RichReporter
from fugue.core.flow import ApproveMerge, ReadyToMerge, RunReporter
from fugue.core.github import Github
from fugue.core.github.reviews import Reviews
from fugue.core.reporting import Answer, Ask, Reporter
from fugue.errors import FlowStopped, GitHubError
from fugue.models import (
    Check,
    ChecksResult,
    ProjectItem,
    PullRequest,
    ReviewThread,
    ThreadComment,
    Ticket,
)

HEAD = "0123456789abcdef0123456789abcdef01234567"
OLD_HEAD = "f" * 40
UPDATED = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def pull() -> PullRequest:
    return PullRequest(
        number=273,
        title="Deliver ticket",
        state="open",
        head="feature/273-delivery",
        base="develop",
        sha=OLD_HEAD,
        updated_at=UPDATED,
        url="https://github.com/Folt-CLI/fugue/pull/273",
    )


@pytest.fixture
def github() -> MagicMock:
    github = MagicMock(spec=Github, slug="Folt-CLI/fugue")
    github.repository = MagicMock(owner="Folt-CLI", name="fugue", slug=github.slug)
    github.pr = MagicMock(comment=AsyncMock(), merge=AsyncMock(), close=AsyncMock())
    github.review = MagicMock(threads=AsyncMock(return_value=[]), comment=AsyncMock())
    github.project = MagicMock(item=AsyncMock())
    return github


@pytest.fixture
def reporter() -> MagicMock:
    reporter = MagicMock(spec=Reporter)
    reporter.ask.return_value = Answer(values=("yes",))
    return reporter


def approve(
    github: Github,
    reporter: Reporter,
    pull: PullRequest,
    *,
    checks: ChecksResult | None = None,
    tickets: Sequence[tuple[Ticket, str]] = (),
    left_out: Sequence[Ticket] = (),
    resolution: Sequence[str] = (),
) -> str:
    ready = ReadyToMerge(HEAD, checks if checks is not None else ChecksResult(waited=False))
    return asyncio.run(
        ApproveMerge(github, reporter).perform(
            pull,
            ready,
            tickets,
            left_out=left_out,
            disposition_field="Disposition",
            resolution=resolution,
        )
    )


def ticket(number: int, *, repository: str = "Folt-CLI/fugue", closed: bool = False) -> Ticket:
    return Ticket(
        number=number,
        title=f"Ticket {number}",
        state="closed" if closed else "open",
        updated_at=UPDATED,
        url=f"https://github.com/{repository}/issues/{number}",
    )


def question(reporter: MagicMock) -> Ask:
    reporter.ask.assert_awaited_once()
    asked = reporter.ask.await_args.args[0]
    assert isinstance(asked, Ask)
    return asked


def test_auto_still_asks(github: MagicMock, reporter: MagicMock, pull: PullRequest) -> None:
    run = RunReporter(reporter, run_id="test", flow="merge", record=None, auto=True)

    assert approve(github, run, pull) == HEAD

    asked = question(reporter)
    assert asked.default == "no"
    assert asked.options == ("yes", "no")
    assert not asked.tags
    assert not asked.asked_by
    assert asked.other is None


@pytest.mark.parametrize("values", [("no",), ()])
def test_refused(
    github: MagicMock, reporter: MagicMock, pull: PullRequest, values: tuple[str, ...]
) -> None:
    reporter.ask.return_value = Answer(values=values)

    with pytest.raises(FlowStopped, match="left open"):
        approve(github, reporter, pull)

    github.pr.comment.assert_not_awaited()
    github.pr.merge.assert_not_awaited()
    github.pr.close.assert_not_awaited()


def test_no_input(github: MagicMock, pull: PullRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(typer, "prompt", MagicMock(side_effect=typer.Abort))

    with pytest.raises(FlowStopped, match="no answer"):
        approve(github, RichReporter(), pull)

    github.pr.comment.assert_not_awaited()
    github.pr.merge.assert_not_awaited()
    github.pr.close.assert_not_awaited()


def test_approved(github: MagicMock, reporter: MagicMock, pull: PullRequest) -> None:
    async def comment(number: int, body: str) -> None:
        assert HEAD in question(reporter).body
        assert number == pull.number
        assert HEAD in body
        assert OLD_HEAD not in body
        assert pull.base in body
        assert "developer approved" in body.lower()

    github.pr.comment.side_effect = comment

    assert approve(github, reporter, pull) == HEAD

    body = question(reporter).body
    assert pull.url in body
    assert pull.title in body
    assert pull.base in body
    assert OLD_HEAD not in body
    github.pr.comment.assert_awaited_once()
    github.review.comment.assert_not_awaited()
    github.pr.merge.assert_not_awaited()


def test_no_checks(github: MagicMock, reporter: MagicMock, pull: PullRequest) -> None:
    approve(github, reporter, pull)

    assert "no checks appeared" in question(reporter).body.lower()


def test_checks_show_outcomes(github: MagicMock, reporter: MagicMock, pull: PullRequest) -> None:
    approve(
        github,
        reporter,
        pull,
        checks=ChecksResult(
            checks=(
                Check(name="Tests", status="completed", conclusion="success"),
                Check(name="Package", status="completed", conclusion="skipped"),
                Check(name="Deploy", status="completed", conclusion="cancelled"),
            )
        ),
    )

    lines = question(reporter).body.splitlines()
    assert any("Tests" in line and "passed" in line for line in lines)
    for name in ("Package", "Deploy"):
        assert any(name in line and "skipped" in line and "passed" not in line for line in lines)


def test_left_out(github: MagicMock, reporter: MagicMock, pull: PullRequest) -> None:
    unit = ticket(307, repository="Folt-CLI/other", closed=True)
    unit = unit.model_copy(update={"state_reason": "not_planned"})

    approve(github, reporter, pull, tickets=[(ticket(306), "Merged")], left_out=[unit])

    body = question(reporter).body
    assert "left out" in body.lower()
    assert r"Folt\-CLI\/other\#307" in body
    assert any("#306" in line and "Merged" in line for line in body.splitlines())
    github.project.item.assert_not_awaited()


def test_asks_again(github: MagicMock, reporter: MagicMock, pull: PullRequest) -> None:
    github.client = MagicMock()
    reviews = github.client.rest.pulls.async_list_reviews = AsyncMock(
        return_value=MagicMock(json=lambda: [{"state": "APPROVED", "commit_id": HEAD}])
    )
    github.pr.comments = AsyncMock(return_value=[MagicMock(body=f"Developer approved {HEAD}")])
    reporter.ask.side_effect = [Answer(values=("yes",)), Answer(values=("no",))]

    assert approve(github, reporter, pull) == HEAD
    with pytest.raises(FlowStopped, match="left open"):
        approve(github, reporter, pull)

    assert reporter.ask.await_count == 2
    github.pr.comment.assert_awaited_once()
    github.pr.comments.assert_not_awaited()
    reviews.assert_not_awaited()
    github.pr.merge.assert_not_awaited()


def test_no_conversations(github: MagicMock, reporter: MagicMock, pull: PullRequest) -> None:
    approve(github, reporter, pull)

    body = question(reporter).body.lower()
    assert "no unresolved review conversations" in body
    assert "left out" not in body


def test_conversations_include_later_pages(
    github: MagicMock, reporter: MagicMock, pull: PullRequest
) -> None:
    resolved = {
        "id": "first",
        "path": "resolved.py",
        "isResolved": True,
        "line": 9,
        "comments": {"nodes": []},
    }
    later = {
        "id": "later",
        "path": "later.py",
        "isResolved": False,
        "line": None,
        "comments": {
            "nodes": [
                {
                    "databaseId": 1,
                    "author": {"login": "reviewer"},
                    "body": "```python\nsecond line",
                },
                {"databaseId": 2, "author": {"login": "developer"}, "body": "a reply"},
            ]
        },
    }
    on_line = {**later, "id": "inline", "path": "inline.py", "line": 42}

    def page(nodes: list[dict[str, object]], *, cursor: str | None) -> dict[str, object]:
        threads = {
            "nodes": nodes,
            "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor},
        }
        return {"repository": {"pullRequest": {"reviewThreads": threads}}}

    github.reviewer_client.async_graphql = graphql = AsyncMock(
        side_effect=[
            page([{**resolved, "id": str(i)} for i in range(100)], cursor="next"),
            page([later, on_line], cursor=None),
        ]
    )
    github.review = Reviews(github)

    approve(github, reporter, pull, tickets=[(ticket(306), "Merged")])

    assert graphql.await_count == 2
    first, second = graphql.await_args_list
    assert "after: $after" in first.args[0]
    assert "hasNextPage endCursor" in first.args[0]
    assert first.args[1]["after"] is None
    assert second.args[1]["after"] == "next"
    body = question(reporter).body
    assert r"resolved\.py" not in body
    assert "second line" not in body
    assert "a reply" not in body
    excerpt = next(line for line in body.splitlines() if r"later\.py" in line)
    assert "None" not in excerpt
    assert "reviewer" in excerpt and r"\`\`\`python" in excerpt
    assert any(r"inline\.py\:42" in line for line in body.splitlines())
    assert body.index("#306") > body.index(excerpt)


@pytest.mark.parametrize(
    "excerpt",
    ["</kbd> belongs on the previous line.", "```python", "Use *name* &amp; `[x]`."],
)
def test_conversations_and_other_github_text_render_literally(
    github: MagicMock, pull: PullRequest, monkeypatch: pytest.MonkeyPatch, excerpt: str
) -> None:
    title = "Document </kbd> behavior"
    base = "release/`candidate`_1"
    url = pull.url
    pull = pull.model_copy(update={"title": title, "base": base, "url": f"{url}#review)"})
    check = Check(name="Check </kbd> *name*", status="completed", conclusion="success")
    path = "src/`</kbd>`.py"
    author = "reviewer[bot] </kbd>"
    kept = "Released </kbd>"
    disposition = "_Merged_"
    github.review.threads.return_value = [
        ReviewThread(
            id="thread",
            resolved=False,
            path=path,
            line=42,
            comments=(ThreadComment(id=1, author=author, body=f"{excerpt}\nsecond line"),),
        )
    ]
    github.project.item.return_value = ProjectItem(
        id=1, kind="issue", title="Closed", fields={"Disposition": kept}
    )
    prompt = MagicMock(return_value="no")
    monkeypatch.setattr(typer, "prompt", prompt)
    output = StringIO()
    console = Console(file=output, width=120, record=True)
    reporter = RichReporter(console, quiet=True)

    with pytest.raises(FlowStopped, match="left open"):
        approve(
            github,
            reporter,
            pull,
            checks=ChecksResult(checks=(check,)),
            tickets=[(ticket(305, closed=True), "Merged"), (ticket(306), disposition)],
            left_out=[ticket(307, repository="Folt-CLI/other_repo", closed=True)],
        )

    prompt.assert_called_once_with("Approve the merge? [yes/no]", default="no")
    rendered = output.getvalue()
    assert f'href="{url}#review%29"' in console.export_html()
    assert f"Pull request #{pull.number} {title}" in rendered
    assert f"Base branch {base}" in rendered
    assert f"Head commit {HEAD}" in rendered
    assert f"{check.name} — passed" in rendered
    assert f"{path}:42 — {author} — {excerpt}" in rendered
    assert "second line" not in rendered
    assert f"#305 — {kept} (kept)" in rendered
    assert f"#306 — {disposition}" in rendered
    assert "Folt-CLI/other_repo#307" in rendered
    github.pr.comment.assert_not_awaited()


def test_disposition_for_closed_tickets(
    github: MagicMock, reporter: MagicMock, pull: PullRequest
) -> None:
    github.project.item.side_effect = [
        ProjectItem(id=1, kind="issue", title="Kept", fields={"dIsPoSiTiOn": "Released"}),
        ProjectItem(id=2, kind="issue", title="Missing"),
    ]

    approve(
        github,
        reporter,
        pull,
        tickets=[
            (ticket(304, closed=True), "Merged"),
            (ticket(305, closed=True), "Merged"),
            (ticket(306), "Merged"),
        ],
    )

    lines = question(reporter).body.splitlines()
    kept = next(line for line in lines if "#304" in line)
    assert "Released" in kept and "kept" in kept and "Merged" not in kept
    for number in (305, 306):
        assert any(f"#{number}" in line and "Merged" in line for line in lines)
    assert github.project.item.await_args_list == [
        call(304, columns=("Disposition",)),
        call(305, columns=("Disposition",)),
    ]


@pytest.mark.parametrize("read", ["conversations", "disposition"])
def test_read_fails(github: MagicMock, reporter: MagicMock, pull: PullRequest, read: str) -> None:
    method = github.review.threads if read == "conversations" else github.project.item
    method.side_effect = GitHubError("read failed")

    with pytest.raises(GitHubError, match="read failed"):
        approve(github, reporter, pull, tickets=[(ticket(306, closed=True), "Merged")])

    reporter.ask.assert_not_awaited()
    github.pr.comment.assert_not_awaited()
    github.pr.merge.assert_not_awaited()


def test_comment_fails(github: MagicMock, reporter: MagicMock, pull: PullRequest) -> None:
    github.pr.comment.side_effect = GitHubError("comment failed")

    with pytest.raises(GitHubError, match="comment failed"):
        approve(github, reporter, pull)

    reporter.ask.assert_awaited_once()
    github.pr.comment.assert_awaited_once()
    github.pr.merge.assert_not_awaited()


def test_approve_merge_resolution_lines(
    github: MagicMock, reporter: MagicMock, pull: PullRequest
) -> None:
    tickets = [(ticket(306), "Merged")]
    approve(github, reporter, pull, tickets=tickets)
    baseline = question(reporter).body
    reporter.ask.reset_mock()

    lines = ("**Conflict resolution**", "", "- a.txt — Kept both")
    approve(github, reporter, pull, tickets=tickets, resolution=lines)
    body = question(reporter).body

    before, after = baseline.split("\n\n**Tickets and Dispositions**")
    assert body == "\n\n".join((before, "\n".join(lines), f"**Tickets and Dispositions**{after}"))
