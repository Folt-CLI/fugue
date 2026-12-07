"""Reviews of a pull request: `github.review`.

Reviews and their plain comments are posted as the reviewer app (`fugue-reviewer`) when its
record exists, so they come from a reviewer and not from the person who opened the pull
request, and as the token's own account when it does not.

A conversation has two sides. The reviewer's replies are posted as the app (`reviewer=True`); the
implementation's replies are posted as the token's own account, the author's, so the two can be
told apart. Resolving a conversation is also done with the token's own account: GitHub refuses it
to the app with its present permissions (pull requests: write, contents: read).
"""

from collections.abc import Sequence
from typing import Any, Literal

from fugue.core.github.area import Area
from fugue.models import Comment, Review, ReviewComment, ReviewThread, ThreadComment

type Event = Literal["COMMENT", "APPROVE", "REQUEST_CHANGES"]

THREADS = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          isResolved
          path
          line
          comments(first: 50) {
            nodes { databaseId body author { login } }
          }
        }
      }
    }
  }
}
"""

REPLY = """
mutation($thread: ID!, $body: String!) {
  addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $thread, body: $body}) {
    comment { databaseId }
  }
}
"""

RESOLVE = """
mutation($thread: ID!) {
  resolveReviewThread(input: {threadId: $thread}) { thread { isResolved } }
}
"""


class Reviews(Area):
    async def submit(
        self,
        number: int,
        body: str,
        *,
        event: Event = "COMMENT",
        comments: Sequence[ReviewComment] = (),
        commit: str | None = None,
    ) -> Review:
        """Submit a review of pull request `number`, with a comment on each line given. Each
        comment starts a conversation that can be answered and resolved. `commit` is the commit
        the lines belong to; it defaults to the head."""
        payload: dict[str, Any] = {
            "body": body,
            "event": event,
            "comments": [
                {"path": c.path, "line": c.line, "side": c.side, "body": c.body} for c in comments
            ],
        }
        if commit:
            payload["commit_id"] = commit
        with self._github.guard(f"a review of {self._slug}#{number}"):
            response = await self._github.reviewer_client.arequest(
                "POST",
                f"/repos/{self._owner}/{self._name}/pulls/{number}/reviews",
                json=payload,
            )
        data = response.json()
        return Review(id=data["id"], state=data["state"], url=data["html_url"])

    async def comment(self, number: int, body: str) -> Comment:
        """A plain comment on the pull request's conversation, not part of any review."""
        with self._github.guard(f"{self._slug}#{number}"):
            response = await self._github.reviewer_client.arequest(
                "POST",
                f"/repos/{self._owner}/{self._name}/issues/{number}/comments",
                json={"body": body},
            )
        data = response.json()
        return Comment(
            id=data["id"],
            author=(data.get("user") or {}).get("login", ""),
            body=data["body"],
            created_at=data["created_at"],
            url=data["html_url"],
        )

    async def threads(self, number: int) -> Sequence[ReviewThread]:
        """The conversations on the lines of a pull request, resolved or not."""
        nodes: list[dict[str, Any]] = []
        after: str | None = None
        while True:
            data = await self._graphql(
                THREADS,
                f"the conversations of {self._slug}#{number}",
                reviewer=True,
                owner=self._owner,
                name=self._name,
                number=number,
                after=after,
            )
            page = data["repository"]["pullRequest"]["reviewThreads"]
            nodes.extend(page["nodes"])
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]

        return [
            ReviewThread(
                id=node["id"],
                resolved=node["isResolved"],
                path=node["path"],
                line=node["line"],
                comments=tuple(
                    ThreadComment(
                        id=c["databaseId"],
                        author=(c.get("author") or {}).get("login", ""),
                        body=c["body"],
                    )
                    for c in node["comments"]["nodes"]
                ),
            )
            for node in nodes
        ]

    async def reply(self, thread: str, body: str, *, reviewer: bool = False) -> None:
        """Answer in a conversation: as the author's account, or as the reviewer app."""
        await self._graphql(
            REPLY, "a reply in a conversation", reviewer=reviewer, thread=thread, body=body
        )

    async def resolve(self, thread: str) -> None:
        """Mark a conversation resolved, as the token's own account."""
        await self._graphql(RESOLVE, "resolving a conversation", reviewer=False, thread=thread)

    async def _graphql(self, query: str, subject: str, *, reviewer: bool, **variables: Any) -> Any:
        client = self._github.reviewer_client if reviewer else self._client
        with self._github.guard(subject):
            return await client.async_graphql(query, variables)
