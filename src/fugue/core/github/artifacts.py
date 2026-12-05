"""Artifacts of an issue: `github.artifact`.

GitHub's issue artifacts (public preview) attach Markdown documents to an issue and keep every
edit as a version. Fugue passes information between its agents through them: an M's logic and a
unit's plan live on their tickets.
"""

from collections.abc import Sequence
from typing import Any, ClassVar

from githubkit import Response

from fugue.core.github.area import Area
from fugue.errors import GitHubError
from fugue.models import Artifact

VERSION = "2026-03-10"
"""The API version the artifacts are part of."""


class Artifacts(Area):
    HEADERS: ClassVar[dict[str, str]] = {"X-GitHub-Api-Version": VERSION}

    async def list(
        self, issue: int, *, type: str | None = None, repository: tuple[str, str] | None = None
    ) -> Sequence[Artifact]:
        """The artifacts of an issue, in the order they were made. `type` is `plan`, `generic`,
        `link` or `embedded_html`."""
        params: dict[str, Any] = {"per_page": self.MAX_LIMIT}
        if type:
            params["type"] = type
        artifacts: list[Artifact] = []
        while True:
            response = await self._request(
                "GET",
                f"/issues/{issue}/artifacts",
                f"#{issue}",
                params=params,
                repository=repository,
            )
            artifacts.extend(self._to_artifact(item) for item in response.json())
            if "next" not in response.raw_response.links:
                return artifacts
            params["page"] = params.get("page", 1) + 1

    async def get(
        self, issue: int, number: int, *, repository: tuple[str, str] | None = None
    ) -> Artifact:
        """One artifact of an issue, by its number on the issue. Its body is the latest version."""
        response = await self._request(
            "GET",
            f"/issues/{issue}/artifacts/{number}",
            f"artifact {number} of #{issue}",
            repository=repository,
        )
        data = response.json()
        return self._to_artifact(data["artifact"] | {"body": self._latest(data)})

    async def find(self, issue: int, name: str) -> Artifact | None:
        """The artifact with this name, or None. Names are how Fugue finds its own documents."""
        for artifact in await self.list(issue):
            if artifact.name == name:
                return await self.get(issue, artifact.number)
        return None

    async def create(self, issue: int, name: str, body: str, *, type: str = "generic") -> Artifact:
        """Attach a new document to the issue."""
        response = await self._request(
            "POST",
            f"/issues/{issue}/artifacts",
            f"a new artifact on #{issue}",
            json={"type": type, "name": name, "body": body},
        )
        return self._to_artifact(response.json())

    async def update(
        self, issue: int, number: int, *, name: str | None = None, body: str | None = None
    ) -> Artifact:
        """Edit an artifact in place; the old text stays as an earlier version."""
        changes = {key: value for key, value in (("name", name), ("body", body)) if value}
        if not changes:
            raise GitHubError("nothing to change: give a name or a body")
        response = await self._request(
            "PATCH",
            f"/issues/{issue}/artifacts/{number}",
            f"artifact {number} of #{issue}",
            json=changes,
        )
        return self._to_artifact(response.json())

    async def put(self, issue: int, name: str, body: str, *, type: str = "generic") -> Artifact:
        """Make the issue have a document with this name and this text: create it, or edit it in
        place when it is already there."""
        found = await self.find(issue, name)
        if found is None:
            return await self.create(issue, name, body, type=type)
        if found.body == body:
            return found
        return await self.update(issue, found.number, body=body)

    async def delete(self, issue: int, number: int) -> None:
        """Delete an artifact and all its versions. It cannot be undone."""
        await self._request(
            "DELETE", f"/issues/{issue}/artifacts/{number}", f"artifact {number} of #{issue}"
        )

    # ----- inside -----

    async def _request(
        self,
        method: str,
        path: str,
        subject: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        repository: tuple[str, str] | None = None,
    ) -> Response[Any]:
        owner, name = repository or (self._owner, self._name)
        url = f"/repos/{owner}/{name}{path}"
        with self._github.guard(f"{owner}/{name} {subject}" if repository else subject):
            return await self._client.arequest(
                method, url, params=params, json=json, headers=self.HEADERS
            )

    @staticmethod
    def _latest(data: dict[str, Any]) -> str:
        versions = data.get("versions") or []
        return str(versions[0]["body"]) if versions else str(data["artifact"].get("body", ""))

    @staticmethod
    def _to_artifact(item: dict[str, Any]) -> Artifact:
        return Artifact(
            number=item["number"],
            id=item["id"],
            type=item["type"],
            name=item["name"],
            body=item.get("body") or "",
            url=item.get("html_url") or "",
            updated_at=item.get("updated_at"),
        )
