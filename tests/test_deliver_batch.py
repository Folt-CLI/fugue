import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from test_build_batch import BRANCH, CONFIG, BatchBuild
from test_continue_unit import NOW, ticket

from fugue.core.github.pulls import PullRequests
from fugue.core.gitops import Commits
from fugue.core.reporting import Message, PullRequestReady, SilentReporter
from fugue.core.work.batch import Batch, BatchUnit, FinishBatch, PushBatch
from fugue.core.work.size import Size
from fugue.errors import FlowError, GitHubError
from fugue.models import Check, ChecksResult, FieldChange, PullRequest


class BatchDelivery(BatchBuild):
    def __init__(self, path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(path)
        self.batch = replace(self.batch, units=self.batch.units[:2])
        self.push_branch = AsyncMock()
        monkeypatch.setattr(Commits, "push", self.push_branch)
        self.github.config.token = SimpleNamespace(get_secret_value=lambda: "token")
        self.pull = PullRequest(
            number=9,
            title="Batch",
            state="open",
            head=BRANCH,
            base="develop",
            sha=self.base,
            updated_at=NOW,
            url="https://github.com/Folt-CLI/fugue/pull/9",
        )
        self.pr = MagicMock(spec=PullRequests)
        self.github.pr = self.pr
        self.github.issue = MagicMock()
        self.pr.for_branch.return_value = None
        self.pr.create.return_value = self.pull
        self.pr.edit.side_effect = lambda number, body: self.pull.model_copy(update={"body": body})
        self.pr.link_issue.return_value = True
        self.pr.checks.return_value = [Check(name="CI", status="completed", conclusion="success")]
        self.reporter = MagicMock(spec=SilentReporter)

    def push(self) -> PullRequest:
        return asyncio.run(
            PushBatch(self.github, self.reporter).perform(
                self.batch,
                parent=self.parent,
                worktree=self.worktree,
            )
        )

    def finish(self, *, timeout: float = 10) -> ChecksResult:
        return asyncio.run(
            FinishBatch(self.github, self.reporter).perform(
                self.batch,
                pull=self.pull,
                worktree=self.worktree,
                field=CONFIG.status_field,
                done_status=CONFIG.done_status,
                timeout=timeout,
                interval=0,
                grace=0,
            )
        )

    def assert_done(self) -> None:
        assert self.set_status.await_args_list == [
            call(n, CONFIG.status_field, CONFIG.done_status) for n in (5, 6)
        ]


@pytest.fixture
def delivery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BatchDelivery:
    return BatchDelivery(tmp_path, monkeypatch)


def test_first_push_opens_pull(delivery: BatchDelivery) -> None:
    assert delivery.push() == delivery.pull
    delivery.push_branch.assert_awaited_once_with(BRANCH)
    delivery.pr.create.assert_awaited_once_with(
        "Feature[#402]: Ticket 402",
        "## Units\n\n- #5 Ticket 5\n- #6 Ticket 6\n",
        head=BRANCH,
        base="develop",
    )
    delivery.pr.link_issue.assert_awaited_once_with(delivery.pull.number, delivery.parent.url)
    delivery.reporter.report.assert_any_await(PullRequestReady(pull=delivery.pull))


def test_later_push_adds_units(delivery: BatchDelivery) -> None:
    delivery.pr.for_branch.return_value = delivery.pull.model_copy(
        update={"body": "## Units\n\n- #5 Ticket 5\n"}
    )
    delivery.batch = Batch(
        tuple(BatchUnit(ticket(n, "Task"), CONFIG.review_status, Size.S, False) for n in (7, 8)),
        (),
        (),
    )
    pull = delivery.push()

    assert pull.number == delivery.pull.number
    assert pull.body == "## Units\n\n- #5 Ticket 5\n- #7 Ticket 7\n- #8 Ticket 8\n"
    delivery.push_branch.assert_awaited_once_with(BRANCH)
    delivery.pr.edit.assert_awaited_once_with(pull.number, body=pull.body)
    delivery.pr.create.assert_not_awaited()


def test_checks_pass_all_done(delivery: BatchDelivery) -> None:
    delivery.commit_units(5, 6)
    assert delivery.finish().passed
    delivery.pr.checks.assert_awaited_once_with(
        delivery.pull.number, sha=str(delivery.repo.head.target)
    )
    delivery.assert_done()


def test_checks_fail_none_done(delivery: BatchDelivery) -> None:
    delivery.pr.checks.return_value = [Check(name="CI", status="completed", conclusion="failure")]
    assert [check.name for check in delivery.finish().failed] == ["CI"]
    delivery.set_status.assert_not_awaited()


def test_cancelled_check_fails_batch(delivery: BatchDelivery) -> None:
    check = Check(name="CI", status="completed", conclusion="cancelled", url="ci-url")
    delivery.pr.checks.return_value = [check]

    result = delivery.finish()

    delivery.set_status.assert_not_awaited()
    assert result.waited
    assert not result.passed
    assert result.failed == (check,)


def test_no_checks_warns_and_done(delivery: BatchDelivery) -> None:
    delivery.pr.checks.return_value = []
    assert not delivery.finish().waited
    assert any(
        isinstance(event, Message)
        and event.level == "warning"
        and event.text.startswith("No checks appeared on")
        for (event,), _ in delivery.reporter.report.await_args_list
    )
    delivery.assert_done()


def test_never_merges_or_closes(delivery: BatchDelivery) -> None:
    assert delivery.push().state == "open"
    assert delivery.finish().passed
    assert delivery.github.issue.mock_calls == []
    assert [entry[0] for entry in delivery.pr.mock_calls] == [
        "for_branch",
        "create",
        "link_issue",
        "checks",
    ]


def test_listed_units_not_edited(delivery: BatchDelivery) -> None:
    delivery.pr.for_branch.return_value = delivery.pull.model_copy(
        update={"body": "## Units\n\n- #5 Ticket 5\n- #6 Ticket 6\n"}
    )
    delivery.push()
    delivery.pr.edit.assert_not_awaited()


def test_failed_edit_names_missing_units_and_still_links(delivery: BatchDelivery) -> None:
    delivery.pr.for_branch.return_value = delivery.pull
    delivery.pr.edit.side_effect = GitHubError("Cannot edit")
    assert delivery.push() == delivery.pull
    delivery.push_branch.assert_awaited_once_with(BRANCH)
    delivery.pr.link_issue.assert_awaited_once_with(delivery.pull.number, delivery.parent.url)
    delivery.reporter.report.assert_any_await(
        Message(text="Could not list #5, #6 in the pull request: Cannot edit", level="warning")
    )


def test_timeout_moves_nothing(delivery: BatchDelivery) -> None:
    delivery.pr.checks.return_value = [Check(name="CI", status="in_progress")]
    with pytest.raises(FlowError, match="did not finish"):
        delivery.finish(timeout=0)
    delivery.set_status.assert_not_awaited()


def test_done_move_fails_partway(delivery: BatchDelivery) -> None:
    delivery.set_status.side_effect = [
        FieldChange(issue=5, field=CONFIG.status_field, value=CONFIG.done_status),
        GitHubError("Cannot move #6"),
    ]
    with pytest.raises(GitHubError, match="Cannot move #6"):
        delivery.finish()
    delivery.assert_done()


def test_xs_only_batch_done(delivery: BatchDelivery) -> None:
    delivery.batch = replace(
        delivery.batch,
        units=tuple(
            replace(unit, size=Size.XS, status=CONFIG.started_status)
            for unit in delivery.batch.units
        ),
    )
    delivery.push()
    assert delivery.finish().passed
    delivery.assert_done()


def test_empty_batch_is_not_pushed(delivery: BatchDelivery) -> None:
    delivery.batch = replace(delivery.batch, units=())
    with pytest.raises(FlowError, match="the batch has no units"):
        delivery.push()
    delivery.push_branch.assert_not_awaited()
