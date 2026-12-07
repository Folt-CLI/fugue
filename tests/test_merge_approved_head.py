import asyncio
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, call

import pytest
from githubkit import GitHub as Client
from githubkit.exception import GraphQLFailed, RequestError, RequestFailed, RequestTimeout
from githubkit.graphql import GraphQLResponse
from githubkit.response import Response
from httpx2 import ReadTimeout, Request
from httpx2 import Response as HTTPResponse

from fugue.core.flow import DeliveryKind, MergeApprovedHead, UnitsCheck
from fugue.core.github import Github
from fugue.core.github.pulls import PullRequests
from fugue.core.reporting import SilentReporter
from fugue.errors import FlowError, GitHubError
from fugue.models import PullRequest, Ticket

HEAD = "0123456789abcdef"
MOVED_HEAD = "abcdef0123456789"
BASE_HEAD = "23456789abcdef01"
DONE = "S5: Done"
IN_IMPLEMENTATION = "S4: In Implementation"
NOW = datetime(2026, 12, 1, tzinfo=UTC)


def ticket(number: int) -> Ticket:
    return Ticket(
        number=number,
        title=f"Ticket {number}",
        state="open",
        updated_at=NOW,
        url=f"https://github.com/Folt-CLI/fugue/issues/{number}",
    )


@pytest.fixture
def pull() -> PullRequest:
    return PullRequest(
        number=273,
        title="Deliver ticket",
        state="open",
        head="feature/273-delivery",
        base="develop",
        sha=HEAD,
        updated_at=NOW,
        url="https://github.com/Folt-CLI/fugue/pull/273",
    )


@pytest.fixture
def github(pull: PullRequest) -> MagicMock:
    github = MagicMock(spec=Github)
    github.config = SimpleNamespace(project=2)
    github.repository = SimpleNamespace(owner="Folt-CLI", name="fugue", slug="Folt-CLI/fugue")
    github.slug = github.repository.slug
    github.issue = MagicMock()
    github.issue.sub_issues = AsyncMock(return_value=[ticket(308)])
    github.project = MagicMock()
    github.project.item = AsyncMock(return_value=SimpleNamespace(fields={"Status": DONE}))
    github.branch = MagicMock()
    github.branch.default = AsyncMock(return_value="develop")
    github.pr = PullRequests(github)
    github.pr.get = AsyncMock(side_effect=[pull, merged_pull(pull)])
    github.guard = MagicMock(side_effect=lambda subject: nullcontext())
    github.client = MagicMock()
    github.client.async_graphql = AsyncMock(return_value=merge_commit_with_parents(BASE_HEAD, HEAD))
    github.single_attempt_client = MagicMock()
    github.single_attempt_client.rest.pulls.async_merge = AsyncMock()
    return github


def merged_pull(pull: PullRequest) -> PullRequest:
    return pull.model_copy(update={"state": "merged"})


def merge_commit_with_parents(*shas: str) -> dict[str, object]:
    return {
        "repository": {
            "pullRequest": {"mergeCommit": {"parents": {"nodes": [{"oid": sha} for sha in shas]}}}
        }
    }


def merge(
    github: Github,
    pull: PullRequest,
    *,
    sha: str = HEAD,
    units: UnitsCheck | None = None,
    base: str | None = "develop",
) -> PullRequest:
    action = MergeApprovedHead(github, SilentReporter())
    return asyncio.run(
        action.perform(
            pull,
            sha,
            ticket(307),
            kind=DeliveryKind.M if units is not None else DeliveryKind.STANDALONE_UNIT,
            units=units,
            base=base,
            field="Status",
            done=DONE,
        )
    )


def merge_response_error(status: int, body: bytes) -> RequestFailed:
    request = Request("PUT", "https://api.github.com/repos/Folt-CLI/fugue/pulls/273/merge")
    return RequestFailed(Response(HTTPResponse(status, content=body, request=request), object))


def test_moved_head(github: MagicMock, pull: PullRequest) -> None:
    moved = pull.model_copy(update={"sha": MOVED_HEAD})
    merged = merged_pull(moved)
    github.pr.get.side_effect = [moved, moved, merged]
    github.client.async_graphql.return_value = merge_commit_with_parents(BASE_HEAD, MOVED_HEAD)
    request = github.single_attempt_client.rest.pulls.async_merge

    with pytest.raises(FlowError, match="head"):
        merge(github, pull)

    request.assert_not_awaited()
    assert merge(github, moved, sha=MOVED_HEAD) == merged
    request.assert_awaited_once_with(
        "Folt-CLI", "fugue", pull.number, merge_method="merge", sha=MOVED_HEAD
    )


@pytest.mark.parametrize("added", [True, False])
def test_changed_units(github: MagicMock, pull: PullRequest, added: bool) -> None:
    unit = ticket(308)
    if added:
        github.issue.sub_issues.return_value = [unit, ticket(309)]
    else:
        github.project.item.return_value.fields["Status"] = IN_IMPLEMENTATION

    with pytest.raises(FlowError, match="units"):
        merge(github, pull, units=UnitsCheck(counted=(unit,), left_out=()))

    github.single_attempt_client.rest.pulls.async_merge.assert_not_awaited()
    github.pr.get.assert_not_awaited()


def test_standalone_not_done(github: MagicMock, pull: PullRequest) -> None:
    github.project.item.return_value.fields["Status"] = IN_IMPLEMENTATION

    with pytest.raises(FlowError, match=r"#307 is not S5: Done"):
        merge(github, pull)

    github.single_attempt_client.rest.pulls.async_merge.assert_not_awaited()
    github.pr.get.assert_not_awaited()


@pytest.mark.parametrize(
    ("status", "body", "suffix"),
    [
        (
            405,
            b'{"message":"Branch protection prevents this merge"}',
            ": Branch protection prevents this merge",
        ),
        (403, b'{"message":"The token lacks permission"}', ": The token lacks permission"),
        (405, b"<html>", ""),
        (405, b"[]", ""),
        (405, b"{}", ""),
    ],
)
def test_refusal(
    github: MagicMock, pull: PullRequest, status: int, body: bytes, suffix: str
) -> None:
    github.single_attempt_client.rest.pulls.async_merge.side_effect = merge_response_error(
        status, body
    )

    with pytest.raises(GitHubError) as raised:
        merge(github, pull)

    assert (
        str(raised.value) == f"GitHub refused to merge Folt-CLI/fugue#273 (HTTP {status}){suffix}"
    )
    github.pr.get.assert_awaited_once_with(pull.number)


def test_unclear_merged(github: MagicMock, pull: PullRequest) -> None:
    github.single_attempt_client.rest.pulls.async_merge.side_effect = RequestTimeout(
        ReadTimeout("timed out")
    )

    assert merge(github, pull).state == "merged"
    assert github.pr.get.await_args_list == [call(pull.number)] * 2
    github.client.async_graphql.assert_awaited_once_with(
        ANY, {"owner": "Folt-CLI", "name": "fugue", "number": pull.number}
    )
    assert "parents(first: 3)" in github.client.async_graphql.await_args.args[0]


@pytest.mark.parametrize(
    "parents", [(BASE_HEAD, MOVED_HEAD), (HEAD, MOVED_HEAD), (HEAD,), (BASE_HEAD, HEAD, MOVED_HEAD)]
)
def test_unclear_merged_without_approved_head(
    github: MagicMock, pull: PullRequest, parents: tuple[str, ...]
) -> None:
    github.single_attempt_client.rest.pulls.async_merge.side_effect = RequestTimeout(
        ReadTimeout("timed out")
    )
    github.client.async_graphql.return_value = merge_commit_with_parents(*parents)

    with pytest.raises(FlowError, match=r"not confirmed.*approved head.*timed out"):
        merge(github, pull)

    github.client.async_graphql.assert_awaited_once()


@pytest.mark.parametrize(
    ("reason", "detail"), [("connection lost", "connection lost"), ("", "RequestError")]
)
def test_unclear_open(github: MagicMock, pull: PullRequest, reason: str, detail: str) -> None:
    github.single_attempt_client.rest.pulls.async_merge.side_effect = RequestError(
        ConnectionError(reason)
    )
    github.pr.get.side_effect = [pull, pull]

    with pytest.raises(FlowError, match=rf"not confirmed.*{detail}"):
        merge(github, pull)

    assert github.pr.get.await_args_list == [call(pull.number)] * 2


@pytest.mark.parametrize("status", [405, 409])
def test_lost_race(github: MagicMock, pull: PullRequest, status: int) -> None:
    github.single_attempt_client.rest.pulls.async_merge.side_effect = merge_response_error(
        status, b'{"message":"Pull request was already merged"}'
    )

    with pytest.raises(GitHubError, match="Pull request was already merged"):
        merge(github, pull)

    github.pr.get.assert_awaited_once_with(pull.number)


@pytest.mark.parametrize("state", ["closed", "merged"])
def test_not_open(github: MagicMock, pull: PullRequest, state: str) -> None:
    github.pr.get.side_effect = [pull.model_copy(update={"state": state})]

    with pytest.raises(FlowError, match="no longer open"):
        merge(github, pull)

    github.single_attempt_client.rest.pulls.async_merge.assert_not_awaited()


@pytest.mark.parametrize("default", ["develop", "main"])
def test_retargeted(github: MagicMock, pull: PullRequest, default: str) -> None:
    retargeted = pull.model_copy(update={"base": "main"})
    github.pr.get.side_effect = [retargeted, merged_pull(retargeted)]
    github.branch.default.return_value = default

    with pytest.raises(FlowError, match=r"main.*develop"):
        merge(github, pull, base=None)

    github.branch.default.assert_awaited_once_with()
    github.single_attempt_client.rest.pulls.async_merge.assert_not_awaited()


def test_left_out(github: MagicMock, pull: PullRequest) -> None:
    unit = ticket(308)
    github.issue.sub_issues.return_value = [
        unit.model_copy(update={"state": "closed", "state_reason": "not_planned"}),
        ticket(309),
    ]

    with pytest.raises(FlowError, match="units"):
        merge(github, pull, units=UnitsCheck(counted=(unit, ticket(309)), left_out=()))

    github.single_attempt_client.rest.pulls.async_merge.assert_not_awaited()


def test_left_out_compared_by_url(github: MagicMock, pull: PullRequest) -> None:
    unit = ticket(308)
    left_out = ticket(309).model_copy(update={"state": "closed", "state_reason": "not_planned"})
    other_repository = left_out.model_copy(
        update={"url": "https://github.com/Folt-CLI/other/issues/309"}
    )
    github.issue.sub_issues.return_value = [unit, other_repository]

    with pytest.raises(FlowError, match="units"):
        merge(github, pull, units=UnitsCheck(counted=(unit,), left_out=(left_out,)))

    github.single_attempt_client.rest.pulls.async_merge.assert_not_awaited()


def test_same_units_in_different_order(github: MagicMock, pull: PullRequest) -> None:
    first, second = ticket(308), ticket(309)
    github.issue.sub_issues.return_value = [second, first]

    assert (
        merge(github, pull, units=UnitsCheck(counted=(first, second), left_out=())).state
        == "merged"
    )


def test_server_error(github: MagicMock, pull: PullRequest) -> None:
    request = github.single_attempt_client.rest.pulls.async_merge
    request.side_effect = merge_response_error(503, b'{"message":"Unavailable"}')
    requests = MagicMock()
    requests.attach_mock(github.pr.get, "get")
    requests.attach_mock(request, "merge")

    assert merge(github, pull).state == "merged"
    assert requests.mock_calls == [
        call.get(pull.number),
        call.merge("Folt-CLI", "fugue", pull.number, merge_method="merge", sha=HEAD),
        call.get(pull.number),
    ]


@pytest.mark.parametrize(
    "result",
    [
        {"state": "open"},
        {"state": "merged", "base": "main"},
        GitHubError("Cannot read the pull request"),
        RequestError(ConnectionError("Connection closed")),
    ],
)
def test_unconfirmed(
    github: MagicMock, pull: PullRequest, result: dict[str, str] | Exception
) -> None:
    confirmation = pull.model_copy(update=result) if isinstance(result, dict) else result
    github.pr.get.side_effect = [pull, confirmation]

    with pytest.raises(FlowError, match=r"(not confirmed|could not be confirmed)"):
        merge(github, pull)

    github.single_attempt_client.rest.pulls.async_merge.assert_awaited_once()
    assert github.pr.get.await_args_list == [call(pull.number)] * 2
    github.client.async_graphql.assert_not_awaited()


def test_unconfirmed_without_merge_commit(github: MagicMock, pull: PullRequest) -> None:
    github.client.async_graphql.return_value = {
        "repository": {"pullRequest": {"mergeCommit": None}}
    }

    with pytest.raises(FlowError, match=r"not confirmed.*approved head"):
        merge(github, pull)

    github.client.async_graphql.assert_awaited_once()


def test_unconfirmed_when_merge_commit_cannot_be_read(github: MagicMock, pull: PullRequest) -> None:
    github.client.async_graphql.side_effect = RequestError(ConnectionError("Connection closed"))

    with pytest.raises(FlowError, match=r"could not be confirmed.*Connection closed"):
        merge(github, pull)


def test_unconfirmed_when_graphql_returns_errors(github: MagicMock, pull: PullRequest) -> None:
    github.client.async_graphql.side_effect = GraphQLFailed(
        GraphQLResponse.model_validate(
            {"errors": [{"message": "Cannot read the merge commit"}, {"message": "Access denied"}]}
        )
    )

    with pytest.raises(
        FlowError, match=r"could not be confirmed.*Cannot read the merge commit.*Access denied"
    ):
        merge(github, pull)


def test_unconfirmed_when_graphql_is_rate_limited(
    github: MagicMock, pull: PullRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = Request("POST", "https://api.github.com/graphql")
    response = HTTPResponse(
        200,
        request=request,
        json={"errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded"}]},
    )
    client = Client()
    monkeypatch.setattr(
        client, "arequest", AsyncMock(return_value=Response(response, GraphQLResponse))
    )
    github.client = client
    github.guard.side_effect = lambda subject: Github.guard(github, subject)

    with pytest.raises(FlowError, match=r"could not be confirmed.*API rate limit exceeded"):
        merge(github, pull)
