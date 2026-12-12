import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from githubkit.exception import RequestFailed
from githubkit.response import Response
from httpx2 import Request
from httpx2 import Response as HTTPResponse

from fugue.core.flow import Naming
from fugue.core.github import Github
from fugue.core.github.pulls import PullRequests
from fugue.errors import GitHubError
from fugue.models import PullRequest, Ticket

REPOSITORY = "Folt-CLI/fugue"
PREFIX = "feature/304-"
UPDATED = datetime(2026, 12, 3, tzinfo=UTC)
NO_DELIVERY_PULL = (
    "no pull request to deliver: Folt-CLI/fugue has none open or merged from a branch "
    "starting with feature/304- (one closed without merging does not count)"
)


@pytest.fixture
def github() -> MagicMock:
    github = MagicMock(spec=Github)
    github.repository = SimpleNamespace(owner="Folt-CLI", name="fugue", slug=REPOSITORY)
    github.client = MagicMock()
    github.client.rest.pulls.async_list = AsyncMock(return_value=SimpleNamespace(parsed_data=[]))
    return github


def raw_pull(
    number: int,
    *,
    branch: str = "feature/304-delivery",
    repository: str | None = REPOSITORY,
    state: str = "open",
    merged_at: datetime | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        number=number,
        title="Delivery",
        body=None,
        state=state,
        merged_at=merged_at,
        draft=False,
        head=SimpleNamespace(
            ref=branch,
            sha="abc123",
            repo=SimpleNamespace(full_name=repository) if repository is not None else None,
        ),
        base=SimpleNamespace(ref="develop"),
        labels=[],
        user=None,
        updated_at=UPDATED,
        html_url=f"https://github.com/{REPOSITORY}/pull/{number}",
    )


def find(github: Github, prefix: str = PREFIX) -> PullRequest:
    return asyncio.run(PullRequests(github).for_delivery(prefix))


def ticket(title: str) -> Ticket:
    return Ticket(
        number=304,
        title=title,
        state="open",
        issue_type="Feature",
        updated_at=UPDATED,
        url=f"https://github.com/{REPOSITORY}/issues/304",
    )


def test_open_beats_merged(github: MagicMock) -> None:
    github.client.rest.pulls.async_list.return_value = SimpleNamespace(
        parsed_data=[raw_pull(307), raw_pull(306, state="closed", merged_at=UPDATED)]
    )

    pull = find(github)

    assert pull.number == 307
    assert pull.state == "open"


def test_latest_merged(github: MagicMock) -> None:
    github.client.rest.pulls.async_list.return_value = SimpleNamespace(
        parsed_data=[
            raw_pull(307, state="closed", merged_at=datetime(2026, 12, 2, tzinfo=UTC)),
            raw_pull(306, state="closed", merged_at=UPDATED),
        ]
    )

    pull = find(github)

    assert pull.number == 306
    assert pull.state == "merged"


def test_renamed_ticket(github: MagicMock) -> None:
    naming = Naming()
    branch = naming.branch(ticket("Original title"))
    renamed = ticket("New title")
    github.client.rest.pulls.async_list.return_value = SimpleNamespace(
        parsed_data=[raw_pull(306, branch=branch, repository="folt-cli/Fugue")]
    )

    assert naming.branch(renamed) != branch
    assert find(github, naming.prefix(renamed)).head == branch


def test_no_pull_request(github: MagicMock) -> None:
    with pytest.raises(GitHubError) as raised:
        find(github)

    assert str(raised.value) == NO_DELIVERY_PULL
    assert github.client.mock_calls == [
        call.rest.pulls.async_list("Folt-CLI", "fugue", state="all", per_page=100, page=1)
    ]


def test_closed_unmerged(github: MagicMock) -> None:
    github.client.rest.pulls.async_list.return_value = SimpleNamespace(
        parsed_data=[raw_pull(306, state="closed")]
    )

    with pytest.raises(GitHubError) as raised:
        find(github)

    assert str(raised.value) == NO_DELIVERY_PULL
    assert github.client.mock_calls == [
        call.rest.pulls.async_list("Folt-CLI", "fugue", state="all", per_page=100, page=1)
    ]


def test_number_prefix(github: MagicMock) -> None:
    github.client.rest.pulls.async_list.return_value = SimpleNamespace(
        parsed_data=[raw_pull(306, branch="feature/304-x")]
    )
    earlier_ticket = ticket("Delivery").model_copy(update={"number": 30})

    assert Naming().prefix(earlier_ticket) == "feature/30-"
    with pytest.raises(GitHubError):
        find(github, Naming().prefix(earlier_ticket))


@pytest.mark.parametrize("repository", ["fork/fugue", None])
def test_other_repository(github: MagicMock, repository: str | None) -> None:
    github.client.rest.pulls.async_list.return_value = SimpleNamespace(
        parsed_data=[raw_pull(306, repository=repository)]
    )

    with pytest.raises(GitHubError):
        find(github)


def test_second_page(github: MagicMock) -> None:
    github.client.rest.pulls.async_list.side_effect = [
        SimpleNamespace(
            parsed_data=[
                raw_pull(number, branch="feature/303-other") for number in range(406, 306, -1)
            ]
        ),
        SimpleNamespace(parsed_data=[raw_pull(306)]),
    ]

    assert find(github).number == 306
    assert github.client.rest.pulls.async_list.await_args_list == [
        call("Folt-CLI", "fugue", state="all", per_page=100, page=1),
        call("Folt-CLI", "fugue", state="all", per_page=100, page=2),
    ]


def test_newest_open(github: MagicMock) -> None:
    github.client.rest.pulls.async_list.return_value = SimpleNamespace(
        parsed_data=[raw_pull(307, branch="feature/304-renamed"), raw_pull(306)]
    )

    assert find(github).number == 307


def test_empty_slug(github: MagicMock) -> None:
    naming = Naming()
    untitled = ticket("?!")
    branch = naming.branch(untitled)
    github.client.rest.pulls.async_list.return_value = SimpleNamespace(
        parsed_data=[raw_pull(306, branch=branch)]
    )

    assert branch == PREFIX
    assert find(github, naming.prefix(untitled)).head == branch


def test_commit_message(github: MagicMock) -> None:
    sha = "a" * 40
    git = github.client.rest.git
    git.async_get_commit = AsyncMock(
        return_value=SimpleNamespace(parsed_data=SimpleNamespace(message="Merge develop"))
    )
    pulls = PullRequests(github)

    assert asyncio.run(pulls.commit_message(sha)) == "Merge develop"
    git.async_get_commit.assert_awaited_once_with("Folt-CLI", "fugue", sha)
    github.guard.assert_called_once_with(f"commit {sha[:7]} of {REPOSITORY}")

    request = Request("GET", f"https://api.github.com/repos/{REPOSITORY}/git/commits/{sha}")
    git.async_get_commit.side_effect = RequestFailed(
        Response(HTTPResponse(404, request=request), object)
    )
    assert asyncio.run(pulls.commit_message(sha)) is None

    github.guard.side_effect = Github.guard.__get__(github)
    git.async_get_commit.side_effect = RequestFailed(
        Response(HTTPResponse(500, request=request), object)
    )
    with pytest.raises(GitHubError, match=f"HTTP 500 for commit {sha[:7]}"):
        asyncio.run(pulls.commit_message(sha))
