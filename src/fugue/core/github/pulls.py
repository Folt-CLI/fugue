"""Pull requests: `github.pr`."""

import re
from collections.abc import Sequence
from typing import Any, Literal

from githubkit.exception import GraphQLFailed, PrimaryRateLimitExceeded, RequestFailed
from githubkit.utils import UNSET

from fugue.core.github.area import Area
from fugue.errors import GitHubError
from fugue.models import Check, Comment, PullRequest

CLOSING_ISSUES = """
query($owner: String!, $name: String!, $number: Int!, $url: URI!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      id
      closingIssuesReferences(first: 100) {
        nodes { id }
      }
    }
  }
  resource(url: $url) {
    ... on Issue { id }
  }
}
"""

ADD_CLOSE_ISSUE_REFERENCES = """
mutation($issue: ID!, $pull: ID!) {
  addCloseIssueReferences(input: {issueId: $issue, pullRequestIds: [$pull]}) {
    issue { id }
  }
}
"""

MERGE_COMMIT = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      mergeCommit {
        parents(first: 3) {
          nodes { oid }
        }
      }
    }
  }
}
"""


class PullRequests(Area):
    async def get(self, number: int) -> PullRequest:
        """Read pull request `number`."""
        with self._github.guard(f"{self._slug}#{number}"):
            response = await self._client.rest.pulls.async_get(self._owner, self._name, number)
        return self._to_pull_request(response.parsed_data)

    async def list(
        self,
        *,
        state: Literal["open", "closed", "all"] = "open",
        base: str | None = None,
        limit: int = 30,
    ) -> Sequence[PullRequest]:
        """Pull requests of the repository, newest first."""
        with self._github.guard(f"pull requests of {self._slug}"):
            response = await self._client.rest.pulls.async_list(
                self._owner,
                self._name,
                state=state,
                base=base if base else UNSET,
                per_page=self._page(limit),
            )
        return [self._to_pull_request(pull) for pull in self._each(response.parsed_data)][:limit]

    async def for_branch(self, branch: str) -> PullRequest | None:
        """The open pull request that comes from `branch`, or None when there is none."""
        with self._github.guard(f"pull requests of {self._slug}"):
            response = await self._client.rest.pulls.async_list(
                self._owner, self._name, state="open", head=f"{self._owner}:{branch}", per_page=1
            )
        found = self._each(response.parsed_data)
        return self._to_pull_request(found[0]) if found else None

    async def for_delivery(self, prefix: str) -> PullRequest:
        """Find the newest open or most recently merged pull request for the branch prefix."""
        open_pull = None
        latest_merged = None
        repository = self._slug.lower()
        page = 1
        while True:
            with self._github.guard(f"pull requests of {self._slug}"):
                response = await self._client.rest.pulls.async_list(
                    self._owner, self._name, state="all", per_page=self.MAX_LIMIT, page=page
                )
            pulls = self._each(response.parsed_data)
            for pull in pulls:
                head = pull.head
                if (
                    not head.ref.startswith(prefix)
                    or head.repo is None
                    or head.repo.full_name.lower() != repository
                ):
                    continue
                if pull.state == "open":
                    if open_pull is None:
                        open_pull = pull
                elif pull.merged_at is not None and (
                    latest_merged is None or pull.merged_at > latest_merged.merged_at
                ):
                    latest_merged = pull
            if len(pulls) < self.MAX_LIMIT:
                break
            page += 1

        chosen = open_pull if open_pull is not None else latest_merged
        if chosen is None:
            raise GitHubError(
                f"no pull request to deliver: {self._slug} has none open or merged from a branch "
                f"starting with {prefix} (one closed without merging does not count)"
            )
        return self._to_pull_request(chosen)

    async def resolve(self, head: str | None = None, base: str | None = None) -> tuple[str, str]:
        """The branches a pull request would use: (head, base).

        The head defaults to the checked-out branch and the base to the repository's default
        branch. A pull request from a branch into itself is refused.
        """
        source = head or self._github.repository.branch
        if not source:
            raise GitHubError("no branch to open from: check one out or give a head")
        target = base or (await self._github.repo.info()).default_branch
        if source == target:
            raise GitHubError(f"{source} is the base branch: check out a branch or give a head")
        return source, target

    async def create(
        self,
        title: str,
        body: str = "",
        *,
        head: str | None = None,
        base: str | None = None,
        draft: bool = False,
    ) -> PullRequest:
        """Open a pull request. See `resolve` for the default branches."""
        source, target = await self.resolve(head, base)
        with self._github.guard(f"a new pull request in {self._slug}"):
            response = await self._client.rest.pulls.async_create(
                self._owner,
                self._name,
                title=title,
                head=source,
                base=target,
                body=body,
                draft=draft,
            )
        return self._to_pull_request(response.parsed_data)

    async def link_issue(self, number: int, issue_url: str) -> bool:
        """Link the issue to the pull request in Development. Return whether the link was added."""
        subject = f"linking {issue_url} to {self._slug}#{number}"
        with self._github.guard(subject):
            try:
                data = await self._client.async_graphql(
                    CLOSING_ISSUES,
                    {"owner": self._owner, "name": self._name, "number": number, "url": issue_url},
                )
                pull = data["repository"]["pullRequest"]
                issue = data["resource"]
                if not issue:
                    raise GitHubError(f"{subject}: could not resolve the issue")
                if any(
                    node["id"] == issue["id"] for node in pull["closingIssuesReferences"]["nodes"]
                ):
                    return False
                await self._client.async_graphql(
                    ADD_CLOSE_ISSUE_REFERENCES, {"issue": issue["id"], "pull": pull["id"]}
                )
            except (GraphQLFailed, PrimaryRateLimitExceeded) as error:
                if isinstance(error, PrimaryRateLimitExceeded):
                    if not error.response.is_success:
                        raise
                    response = error.response.parsed_data
                else:
                    response = error.response
                messages = ", ".join(item.message for item in response.errors or [])
                raise GitHubError(f"{subject}: {messages}") from error
        return True

    async def edit(
        self,
        number: int,
        *,
        title: str | None = None,
        body: str | None = None,
        base: str | None = None,
    ) -> PullRequest:
        """Change a pull request's title, body or base branch."""
        changes: dict[str, Any] = {}
        if title is not None:
            changes["title"] = title
        if body is not None:
            changes["body"] = body
        if base is not None:
            changes["base"] = base
        if not changes:
            raise GitHubError("nothing to change: give a title, a body or a base")
        return await self._update(number, changes)

    async def close(self, number: int) -> PullRequest:
        """Close a pull request without merging it."""
        return await self._update(number, {"state": "closed"})

    async def reopen(self, number: int) -> PullRequest:
        """Reopen a closed pull request."""
        return await self._update(number, {"state": "open"})

    async def comment(self, number: int, body: str) -> Comment:
        """Add a comment to a pull request."""
        return await self._github.issue.comment(number, body)

    async def comments(self, number: int, *, limit: int = 30) -> Sequence[Comment]:
        """The comments on a pull request, oldest first."""
        return await self._github.issue.comments(number, limit=limit)

    async def merge(
        self, number: int, *, method: Literal["merge", "squash", "rebase"] = "merge"
    ) -> PullRequest:
        """Merge a pull request. The default is a merge commit."""
        with self._github.guard(f"{self._slug}#{number}"):
            await self._client.rest.pulls.async_merge(
                self._owner, self._name, number, merge_method=method
            )
        return await self.get(number)

    async def merge_at(self, number: int, sha: str) -> None:
        """Request a merge commit once, with GitHub checking the approved head SHA."""
        try:
            await self._github.single_attempt_client.rest.pulls.async_merge(
                self._owner, self._name, number, merge_method="merge", sha=sha
            )
        except RequestFailed as error:
            status = error.response.status_code
            if status >= 500:
                raise
            try:
                body = error.response.json()
            except ValueError:
                body = None
            message = body.get("message") if isinstance(body, dict) else None
            reason = f": {message}" if isinstance(message, str) and message else ""
            raise GitHubError(
                f"GitHub refused to merge {self._slug}#{number} (HTTP {status}){reason}"
            ) from error

    async def merged_head(self, number: int) -> str | None:
        """Read the head merged by the pull request's two-parent merge commit."""
        subject = f"merge commit of {self._slug}#{number}"
        with self._github.guard(subject):
            try:
                data = await self._client.async_graphql(
                    MERGE_COMMIT, {"owner": self._owner, "name": self._name, "number": number}
                )
            except (GraphQLFailed, PrimaryRateLimitExceeded) as error:
                if isinstance(error, PrimaryRateLimitExceeded):
                    if not error.response.is_success:
                        raise
                    response = error.response.parsed_data
                else:
                    response = error.response
                messages = ", ".join(item.message for item in response.errors or [])
                raise GitHubError(f"{subject}: {messages}") from error
        commit = data["repository"]["pullRequest"]["mergeCommit"]
        if commit is None:
            return None
        parents = commit["parents"]["nodes"]
        return parents[1]["oid"] if len(parents) == 2 else None

    async def commit_message(self, sha: str) -> str | None:
        """Read the commit message, or return None if GitHub cannot find the commit."""
        with self._github.guard(f"commit {sha[:7]} of {self._slug}"):
            try:
                response = await self._client.rest.git.async_get_commit(
                    self._owner, self._name, sha
                )
            except RequestFailed as error:
                if error.response.status_code == 404:
                    return None
                raise
        return response.parsed_data.message

    async def checks(self, number: int, *, sha: str | None = None) -> Sequence[Check]:
        """The check runs on a commit of the pull request: `sha`, or its current head."""
        sha = sha or (await self.get(number)).sha
        with self._github.guard(f"checks of {self._slug}#{number}"):
            response = await self._client.rest.checks.async_list_for_ref(
                self._owner, self._name, sha, per_page=self.MAX_LIMIT
            )
        return [
            Check(
                name=run.name,
                status=str(run.status),
                conclusion=str(run.conclusion) if run.conclusion else None,
                url=run.html_url or "",
                id=run.id,
            )
            for run in response.parsed_data.check_runs
        ]

    async def check_log(self, check_id: int, *, longest: int = 4000) -> str:
        """What a failed check printed, cut to the part about the failure: from the test summary
        when there is one, and otherwise the end of the log, without the time stamps."""
        with self._github.guard(f"the log of check {check_id}"):
            response = await self._client.arequest(
                "GET", f"/repos/{self._owner}/{self._name}/actions/jobs/{check_id}/logs"
            )
        lines = [re.sub(r"^\S+Z ", "", line) for line in response.text.splitlines()]
        for marker in ("short test summary info", "= FAILURES ="):
            for number, line in enumerate(lines):
                if marker in line:
                    return "\n".join(lines[number:])[:longest]
        return "\n".join(lines)[-longest:]

    async def _update(self, number: int, changes: dict[str, Any]) -> PullRequest:
        with self._github.guard(f"{self._slug}#{number}"):
            response = await self._client.rest.pulls.async_update(
                self._owner, self._name, number, **changes
            )
        return self._to_pull_request(response.parsed_data)

    def _to_pull_request(self, pull: Any) -> PullRequest:
        labels: Sequence[Any] = pull.labels
        merged = pull.merged_at is not None
        mergeable = getattr(pull, "mergeable", None)
        return PullRequest(
            number=pull.number,
            title=pull.title,
            body=pull.body or "",
            state="merged" if merged else ("open" if pull.state == "open" else "closed"),
            draft=bool(pull.draft) if pull.draft is not UNSET else False,
            head=pull.head.ref,
            base=pull.base.ref,
            sha=pull.head.sha,
            labels=tuple(label.name for label in labels if label.name),
            author=pull.user.login if pull.user else "",
            mergeable=mergeable if isinstance(mergeable, bool) else None,
            updated_at=pull.updated_at,
            url=pull.html_url,
        )
