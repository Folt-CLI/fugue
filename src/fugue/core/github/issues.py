"""Issues: `github.issue`."""

from collections.abc import Sequence
from typing import Any, Literal

from githubkit.exception import RequestFailed
from githubkit.utils import UNSET

from fugue.core.github.area import Area
from fugue.errors import GitHubError
from fugue.models import Comment, Ticket


class Issues(Area):
    async def get(self, number: int, *, repository: tuple[str, str] | None = None) -> Ticket:
        """Read issue `number`. A pull request is not a ticket and raises GitHubError."""
        owner, name = repository or (self._owner, self._name)
        subject = f"{owner}/{name}#{number}"
        with self._github.guard(subject):
            response = await self._client.rest.issues.async_get(owner, name, number)
        if response.parsed_data.pull_request is not UNSET:
            raise GitHubError(f"{subject} is a pull request, not a ticket")
        return self._to_ticket(response.parsed_data)

    async def list(
        self,
        *,
        state: Literal["open", "closed", "all"] = "open",
        labels: Sequence[str] = (),
        limit: int = 30,
    ) -> Sequence[Ticket]:
        """Issues of the repository, newest activity first. Pull requests are left out."""
        found: list[Ticket] = []
        page = 1
        while len(found) < limit:
            with self._github.guard(f"issues of {self._slug}"):
                response = await self._client.rest.issues.async_list_for_repo(
                    self._owner,
                    self._name,
                    state=state,
                    labels=",".join(labels) if labels else UNSET,
                    per_page=self.MAX_LIMIT,
                    page=page,
                )
            issues = self._each(response.parsed_data)
            # GitHub lists pull requests as issues, so a page can hold none: keep paging.
            found += [self._to_ticket(i) for i in issues if i.pull_request is UNSET]
            if len(issues) < self.MAX_LIMIT:
                break
            page += 1
        return found[:limit]

    async def create(
        self,
        title: str,
        body: str = "",
        *,
        labels: Sequence[str] = (),
        type: str | None = None,
        milestone: int | None = None,
        assignees: Sequence[str] = (),
        parent: Ticket | None = None,
    ) -> Ticket:
        """Open a new issue and return it. `type` is an issue type of the organisation,
        `milestone` the number of a milestone, and `parent` makes the issue a sub-issue."""
        fields: dict[str, Any] = {}
        if type is not None:
            fields["type"] = type
        if milestone is not None:
            fields["milestone"] = milestone
        if assignees:
            fields["assignees"] = list(assignees)
        if parent is not None:
            fields["parent_issue_id"] = parent.id
        with self._github.guard(f"a new issue in {self._slug}"):
            response = await self._client.rest.issues.async_create(
                self._owner, self._name, title=title, body=body, labels=list(labels), **fields
            )
        return self._to_ticket(response.parsed_data)

    async def block(self, number: int, blocker: Ticket) -> None:
        """Make `blocker` block issue `number`: it cannot be worked until the blocker is closed."""
        with self._github.guard(f"{self._slug}#{number}"):
            await self._client.rest.issues.async_add_blocked_by_dependency(
                self._owner, self._name, number, issue_id=blocker.id
            )

    async def edit(
        self,
        number: int,
        *,
        title: str | None = None,
        body: str | None = None,
        labels: Sequence[str] | None = None,
    ) -> Ticket:
        """Change an issue's title, body or labels. What is left out stays as it is."""
        changes: dict[str, Any] = {}
        if title is not None:
            changes["title"] = title
        if body is not None:
            changes["body"] = body
        if labels is not None:
            changes["labels"] = list(labels)
        if not changes:
            raise GitHubError("nothing to change: give a title, a body or labels")
        return await self._update(number, changes)

    async def close(self, number: int, *, not_planned: bool = False) -> Ticket:
        """Close an issue as completed, or as not planned."""
        reason = "not_planned" if not_planned else "completed"
        return await self._update(number, {"state": "closed", "state_reason": reason})

    async def reopen(self, number: int) -> Ticket:
        """Reopen a closed issue."""
        return await self._update(number, {"state": "open"})

    async def parent(self, number: int) -> Ticket | None:
        """The issue `number` is a sub-issue of, or None when it has no parent."""
        await self.get(number)  # a 404 below must mean "no parent", so the issue has to exist
        try:
            response = await self._client.rest.issues.async_get_parent(
                self._owner, self._name, number
            )
        except RequestFailed as error:
            if error.response.status_code == 404:
                return None
            with self._github.guard(f"the parent of {self._slug}#{number}"):
                raise
        return self._to_ticket(response.parsed_data)

    async def sub_issues(self, number: int, *, limit: int | None = 100) -> Sequence[Ticket]:
        """The sub-issues of an issue, in their order. Pass limit=None to read every page."""
        found: list[Ticket] = []
        page = 1
        while limit is None or len(found) < limit:
            with self._github.guard(f"{self._slug}#{number}"):
                response = await self._client.rest.issues.async_list_sub_issues(
                    self._owner, self._name, number, per_page=self._page(limit or 100), page=page
                )
            found.extend(self._to_ticket(issue) for issue in self._each(response.parsed_data))
            if "next" not in response.raw_response.links:
                break
            page += 1
        return found[:limit]

    async def blocked_by(self, number: int, *, limit: int = 100) -> Sequence[Ticket]:
        """The first page of open and closed issues that block this issue."""
        with self._github.guard(f"{self._slug}#{number}"):
            response = await self._client.rest.issues.async_list_dependencies_blocked_by(
                self._owner, self._name, number, per_page=self._page(limit)
            )
        return [self._to_ticket(issue) for issue in self._each(response.parsed_data)][:limit]

    async def comment(self, number: int, body: str) -> Comment:
        """Add a comment to an issue or a pull request."""
        with self._github.guard(f"{self._slug}#{number}"):
            response = await self._client.rest.issues.async_create_comment(
                self._owner, self._name, number, body=body
            )
        return self._to_comment(response.parsed_data)

    async def comments(self, number: int, *, limit: int = 30) -> Sequence[Comment]:
        """The comments on an issue or a pull request, oldest first."""
        with self._github.guard(f"{self._slug}#{number}"):
            response = await self._client.rest.issues.async_list_comments(
                self._owner, self._name, number, per_page=self._page(limit)
            )
        return [self._to_comment(comment) for comment in self._each(response.parsed_data)][:limit]

    async def _update(self, number: int, changes: dict[str, Any]) -> Ticket:
        with self._github.guard(f"{self._slug}#{number}"):
            response = await self._client.rest.issues.async_update(
                self._owner, self._name, number, **changes
            )
        if response.parsed_data.pull_request is not UNSET:
            raise GitHubError(f"{self._slug}#{number} is a pull request, not a ticket")
        return self._to_ticket(response.parsed_data)

    def _to_ticket(self, issue: Any) -> Ticket:
        labels = (label if isinstance(label, str) else (label.name or "") for label in issue.labels)
        reason = getattr(issue, "state_reason", None)
        return Ticket(
            number=issue.number,
            title=issue.title,
            body=issue.body or "",
            state="open" if issue.state == "open" else "closed",
            state_reason=reason if isinstance(reason, str) else None,
            labels=tuple(label for label in labels if label),
            issue_type=getattr(getattr(issue, "type", None), "name", "") or "",
            author=issue.user.login if issue.user else "",
            comments=issue.comments,
            id=issue.id,
            milestone=self._milestone(issue),
            assignees=tuple(a.login for a in (issue.assignees or []) if a),
            closed_at=getattr(issue, "closed_at", None),
            updated_at=issue.updated_at,
            url=issue.html_url,
        )

    @staticmethod
    def _milestone(issue: Any) -> int | None:
        """The number of the issue's milestone, or None when it has none."""
        milestone = getattr(issue, "milestone", None)
        number = getattr(milestone, "number", None)
        return number if isinstance(number, int) else None

    def _to_comment(self, comment: Any) -> Comment:
        return Comment(
            id=comment.id,
            author=comment.user.login if comment.user else "",
            body=comment.body or "",
            created_at=comment.created_at,
            url=comment.html_url,
        )
