import asyncio
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from githubkit.exception import GraphQLFailed
from githubkit.graphql import GraphQLResponse

from fugue.core.flow.actions.open_pull_request import OpenPullRequest
from fugue.core.flow.pull_body import PullBody
from fugue.core.github import Github
from fugue.core.github.pulls import PullRequests
from fugue.core.gitops import Commits
from fugue.core.reporting import Message, SilentReporter
from fugue.errors import GitHubError
from fugue.models import PullRequest, Ticket

URL = "https://github.com/Folt-CLI/fugue"
OTHER_ISSUE_URL = "https://github.com/Folt-CLI/other/issues/5"
NOW = datetime(2026, 12, 1, tzinfo=UTC)


def ticket(number: int, issue_type: str) -> Ticket:
    return Ticket(
        number=number,
        title=f"Ticket {number}",
        issue_type=issue_type,
        state="open",
        updated_at=NOW,
        url=f"{URL}/issues/{number}",
    )


@pytest.fixture
def pull() -> PullRequest:
    return PullRequest(
        number=11,
        title="Deliver the ticket",
        body="",
        state="open",
        head="feature/5-ticket-5",
        base="develop",
        sha="a" * 40,
        updated_at=NOW,
        url=f"{URL}/pull/11",
    )


@pytest.fixture
def github(pull: PullRequest) -> MagicMock:
    github = MagicMock(spec=Github)
    github.repository = SimpleNamespace(owner="Folt-CLI", name="fugue", slug="Folt-CLI/fugue")
    github.slug = github.repository.slug
    github.guard = MagicMock(return_value=nullcontext())
    github.client = SimpleNamespace(async_graphql=AsyncMock())
    github.pr = SimpleNamespace(
        for_branch=AsyncMock(return_value=None),
        create=AsyncMock(return_value=pull),
        edit=AsyncMock(return_value=pull),
        link_issue=AsyncMock(return_value=True),
    )
    return github


def push(
    github: Github, owner: Ticket, unit: Ticket, pull: PullRequest, reporter: SilentReporter
) -> PullRequest:
    commits = MagicMock(spec=Commits, push=AsyncMock())
    return asyncio.run(
        OpenPullRequest(github, reporter).perform(
            commits, branch=pull.head, base=pull.base, owner=owner, unit=unit
        )
    )


def link_lookup(*linked_ids: str) -> dict[str, object]:
    return {
        "repository": {
            "pullRequest": {
                "id": "pull-id",
                "closingIssuesReferences": {"nodes": [{"id": issue_id} for issue_id in linked_ids]},
            }
        },
        "resource": {"id": "issue-id"},
    }


def link_refusal() -> GraphQLFailed:
    return GraphQLFailed(GraphQLResponse.model_validate({"errors": [{"message": "Access denied"}]}))


def test_first_push_links_m(github: MagicMock, pull: PullRequest) -> None:
    owner = ticket(5, "Feature")
    unit = ticket(7, "Task")

    assert push(github, owner, unit, pull, SilentReporter()) == pull

    github.pr.create.assert_awaited_once_with(
        "Feature[#5]: Ticket 5",
        "## Units\n\n- #7 Ticket 7\n",
        head=pull.head,
        base=pull.base,
    )
    github.pr.link_issue.assert_awaited_once_with(pull.number, owner.url)


def test_unit_title_closes_nothing(github: MagicMock, pull: PullRequest) -> None:
    owner = ticket(5, "Feature")
    unit = ticket(7, "Task").model_copy(update={"title": "Fix #12"})

    push(github, owner, unit, pull, SilentReporter())

    github.pr.create.assert_awaited_once_with(
        "Feature[#5]: Ticket 5",
        "## Units\n\n- #7 F\u200bix #12\n",
        head=pull.head,
        base=pull.base,
    )


def test_unit_number_still_links() -> None:
    unit = ticket(7, "Task").model_copy(update={"title": "Fix #12"})

    body = PullBody.with_unit("## Units\n\n", unit)

    assert body.splitlines()[2].startswith("- #7 ")


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("FIXES #12", "F\u200bIXES #12"),
        ("Closes: #12", "C\u200bloses: #12"),
        ("Fix Folt-CLI/other#3", "F\u200bix Folt-CLI/other#3"),
        (
            "Resolves https://github.com/Folt-CLI/other/issues/3",
            "R\u200besolves https://github.com/Folt-CLI/other/issues/3",
        ),
        ("Fix Folt-CLI/quick-fix#3", "F\u200bix Folt-CLI/quick-fix#3"),
        (
            "Resolves https://github.com/Folt-CLI/quick-fix/issues/3",
            "R\u200besolves https://github.com/Folt-CLI/quick-fix/issues/3",
        ),
        (
            "Fix close-tools/quick.fix#3 and close #12",
            "F\u200bix close-tools/quick.fix#3 and c\u200blose #12",
        ),
        (
            "Resolve https://github.com/close-tools/quick.fix/issues/3?label=fix",
            "R\u200besolve https://github.com/close-tools/quick.fix/issues/3?label=fix",
        ),
        (
            "Close, closed, fixed, resolve, resolved",
            "C\u200blose, c\u200blosed, f\u200bixed, r\u200besolve, r\u200besolved",
        ),
    ],
)
def test_closing_forms_broken(title: str, expected: str) -> None:
    unit = ticket(7, "Task").model_copy(update={"title": title})

    assert PullBody.with_unit("## Units\n\n", unit) == f"## Units\n\n- #7 {expected}\n"
    assert PullBody.title(unit) == f"Task[#7]: {expected}"


@pytest.mark.parametrize("title", ["Fixture for #3", "Add a prefix #3", "Closet #3"])
def test_keyword_inside_word_kept(title: str) -> None:
    unit = ticket(7, "Task").model_copy(update={"title": title})

    assert PullBody.with_unit("## Units\n\n", unit) == f"## Units\n\n- #7 {title}\n"


def test_listed_unit_adds_nothing(github: MagicMock, pull: PullRequest) -> None:
    owner = ticket(5, "Feature")
    unit = ticket(7, "Task").model_copy(update={"title": "Fix #12"})
    pull = pull.model_copy(update={"body": "## Units\n\n- #7 Fix #12\n"})
    github.pr.for_branch.return_value = pull

    assert push(github, owner, unit, pull, SilentReporter()) == pull

    github.pr.edit.assert_not_awaited()


def test_neutralised_title_unchanged() -> None:
    unit = ticket(7, "Task").model_copy(update={"title": "F\u200bix #12"})

    body = PullBody.with_unit("## Units\n\n", unit)

    assert body == "## Units\n\n- #7 F\u200bix #12\n"
    assert PullBody.with_unit(body, unit) == body


def test_standalone_title_closes_nothing(github: MagicMock, pull: PullRequest) -> None:
    unit = ticket(7, "Task").model_copy(update={"title": "Fix #12"})
    pull = pull.model_copy(update={"head": "task/7-ticket-7"})

    push(github, unit, unit, pull, SilentReporter())

    github.pr.create.assert_awaited_once_with(
        "Task[#7]: F\u200bix #12", "Delivers #7.\n", head=pull.head, base=pull.base
    )


def test_owner_title_closes_nothing(github: MagicMock, pull: PullRequest) -> None:
    owner = ticket(5, "Feature").model_copy(update={"title": "Fixes #12"})
    unit = ticket(7, "Task")

    push(github, owner, unit, pull, SilentReporter())

    github.pr.create.assert_awaited_once_with(
        "Feature[#5]: F\u200bixes #12",
        "## Units\n\n- #7 Ticket 7\n",
        head=pull.head,
        base=pull.base,
    )


def test_standalone_unit_linked(github: MagicMock, pull: PullRequest) -> None:
    unit = ticket(7, "Task")
    pull = pull.model_copy(update={"head": "task/7-ticket-7"})
    github.pr.create.return_value = pull
    github.pr.for_branch.side_effect = [None, pull]

    assert push(github, unit, unit, pull, SilentReporter()) == pull
    assert push(github, unit, unit, pull, SilentReporter()) == pull

    github.pr.create.assert_awaited_once_with(
        "Task[#7]: Ticket 7", "Delivers #7.\n", head=pull.head, base=pull.base
    )
    github.pr.edit.assert_not_awaited()
    assert github.pr.link_issue.await_args_list == [call(pull.number, unit.url)] * 2


def test_link_issue_already_linked(github: MagicMock, pull: PullRequest) -> None:
    graphql = github.client.async_graphql
    graphql.return_value = link_lookup("another-issue-id", "issue-id")

    assert asyncio.run(PullRequests(github).link_issue(pull.number, f"{URL}/issues/5")) is False

    graphql.assert_awaited_once()


def test_link_issue_missing(github: MagicMock, pull: PullRequest) -> None:
    graphql = github.client.async_graphql
    graphql.side_effect = [
        link_lookup("another-issue-id"),
        {"addCloseIssueReferences": {"issue": {"id": "issue-id"}}},
    ]
    issue_url = f"{URL}/issues/5"

    assert asyncio.run(PullRequests(github).link_issue(pull.number, issue_url)) is True

    lookup, mutation = graphql.await_args_list
    assert "closingIssuesReferences(first: 100)" in lookup.args[0]
    assert "resource(url: $url)" in lookup.args[0]
    assert lookup.args[1] == {
        "owner": "Folt-CLI",
        "name": "fugue",
        "number": pull.number,
        "url": issue_url,
    }
    assert "addCloseIssueReferences(input:" in mutation.args[0]
    assert "issueId: $issue" in mutation.args[0]
    assert "pullRequestIds: [$pull]" in mutation.args[0]
    assert mutation.args[1] == {"issue": "issue-id", "pull": "pull-id"}


def test_link_failure_warns(github: MagicMock, pull: PullRequest) -> None:
    owner = ticket(5, "Feature").model_copy(update={"url": OTHER_ISSUE_URL})
    unit = ticket(7, "Task")
    pull = pull.model_copy(update={"body": "## Units\n\n- #7 Ticket 7\n"})
    github.pr.create.return_value = pull
    github.pr.for_branch.side_effect = [None, pull]
    github.pr.link_issue = AsyncMock(wraps=PullRequests(github).link_issue)
    graphql = github.client.async_graphql
    graphql.side_effect = [
        link_lookup(),
        link_refusal(),
        link_lookup(),
        {"addCloseIssueReferences": {"issue": {"id": "issue-id"}}},
    ]
    reporter = MagicMock(spec=SilentReporter, report=AsyncMock())

    assert push(github, owner, unit, pull, reporter) == pull
    assert push(github, owner, unit, pull, reporter) == pull

    warnings = [
        entry.args[0]
        for entry in reporter.report.await_args_list
        if isinstance(entry.args[0], Message) and entry.args[0].level == "warning"
    ]
    assert len(warnings) == 1
    assert warnings[0].text.startswith("Could not link Folt-CLI/other#5 to the pull request:")
    assert "Access denied" in warnings[0].text
    assert github.pr.link_issue.await_args_list == [call(pull.number, owner.url)] * 2
    assert graphql.await_count == 4
    github.pr.edit.assert_not_awaited()


def test_link_after_failed_edit(github: MagicMock, pull: PullRequest) -> None:
    owner = ticket(5, "Feature")
    unit = ticket(7, "Task")
    github.pr.for_branch.return_value = pull
    github.pr.edit.side_effect = GitHubError("description edit failed")

    assert push(github, owner, unit, pull, SilentReporter()) == pull

    github.pr.edit.assert_awaited_once()
    github.pr.link_issue.assert_awaited_once_with(pull.number, owner.url)


def test_link_issue_other_repository(github: MagicMock, pull: PullRequest) -> None:
    graphql = github.client.async_graphql
    graphql.side_effect = [link_lookup(), link_refusal()]

    with pytest.raises(GitHubError, match="Access denied"):
        asyncio.run(PullRequests(github).link_issue(pull.number, OTHER_ISSUE_URL))

    assert graphql.await_args_list[0].args[1]["url"] == OTHER_ISSUE_URL
    assert graphql.await_count == 2


def test_more_units_listed_once(github: MagicMock, pull: PullRequest) -> None:
    owner = ticket(5, "Feature")
    first, second, third = (ticket(n, "Task") for n in (7, 8, 9))
    commits = MagicMock(spec=Commits, push=AsyncMock())
    action = OpenPullRequest(github, SilentReporter())

    asyncio.run(
        action.perform(
            commits,
            branch=pull.head,
            base=pull.base,
            owner=owner,
            unit=first,
            more_units=(second, second),
        )
    )
    body = github.pr.create.await_args.args[1]
    assert body == "## Units\n\n- #7 Ticket 7\n- #8 Ticket 8\n"

    github.pr.for_branch.return_value = pull.model_copy(update={"body": body})
    asyncio.run(
        action.perform(
            commits,
            branch=pull.head,
            base=pull.base,
            owner=owner,
            unit=first,
            more_units=(second, third, third),
        )
    )
    github.pr.edit.assert_awaited_once_with(pull.number, body=body + "- #9 Ticket 9\n")
