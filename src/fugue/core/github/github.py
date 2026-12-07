"""The Github class: one object for everything Fugue does on GitHub."""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from githubkit import AppInstallationAuthStrategy
from githubkit import GitHub as _Client
from githubkit.exception import RequestFailed

from fugue.config import GithubConfig
from fugue.core.github.artifacts import Artifacts
from fugue.core.github.branches import Branches
from fugue.core.github.issue_fields import IssueFields
from fugue.core.github.issues import Issues
from fugue.core.github.labels import Labels
from fugue.core.github.projects import Projects
from fugue.core.github.pulls import PullRequests
from fugue.core.github.repos import Repo
from fugue.core.github.reviews import Reviews
from fugue.core.gitops import Repository
from fugue.errors import ConfigError, GitHubError


class Github:
    """Talk to the repository's GitHub.

    `Github()` reads the repository from the `origin` of the current directory and the
    token from GITHUB_TOKEN. Pass a configuration and a repository to use others.

        github = Github()
        ticket = await github.issue.get(246)
        pull = await github.pr.create("Title", head="feature", base="develop")

    Areas: `issue`, `field`, `artifact`, `review`, `pr`, `label`, `branch`, `repo` and `project`.
    """

    def __init__(
        self,
        config: GithubConfig | None = None,
        repository: Repository | None = None,
        *,
        auto_retry: bool = True,
    ) -> None:
        self.config = config or GithubConfig.load()
        self.repository = repository or Repository.discover()
        self.client = _Client(
            self.config.token.get_secret_value(),
            base_url=self.config.api_url,
            auto_retry=auto_retry,
        )
        self.single_attempt_client = _Client(
            self.config.token.get_secret_value(),
            base_url=self.config.api_url,
            auto_retry=False,
        )
        self.issue = Issues(self)
        self.field = IssueFields(self)
        self.artifact = Artifacts(self)
        self.review = Reviews(self)
        self._reviewer: _Client[Any] | None = None
        self.pr = PullRequests(self)
        self.label = Labels(self)
        self.branch = Branches(self)
        self.repo = Repo(self)
        self.project = Projects(self)

    @property
    def reviewer_client(self) -> _Client[Any]:
        """The client reviews are posted with: the reviewer app's when its record exists, so a
        review comes from a reviewer and not from the author of the pull request, and the
        token's own otherwise. The app signs in with its private key, which stays on the machine
        and is read only here."""
        if self._reviewer is None:
            record = self.config.reviewer_app.expanduser()
            if not record.is_file():
                self._reviewer = self.client
            else:
                try:
                    app = json.loads(record.read_text(encoding="utf-8"))
                    key = Path(app["key_path"]).expanduser().read_text(encoding="utf-8")
                    self._reviewer = _Client(
                        AppInstallationAuthStrategy(app["app_id"], key, app["installation_id"]),
                        base_url=self.config.api_url,
                    )
                except (OSError, KeyError, ValueError) as error:
                    raise ConfigError(
                        f"the reviewer app record {record} cannot be used: {error}"
                    ) from error
        return self._reviewer

    @property
    def slug(self) -> str:
        return self.repository.slug

    @contextmanager
    def guard(self, subject: str, *, scopes: Sequence[str] = ()) -> Iterator[None]:
        """Turn a failed request about `subject` into a GitHubError with a clear message.

        `scopes` lists the token scopes that would allow the request, any one of them. When the
        token is a classic one that has none of them, that is named as the cause: GitHub answers
        404 instead of 403 for things a token is not allowed to see.
        """
        try:
            yield
        except RequestFailed as error:
            status = error.response.status_code
            held = error.response.headers.get("x-oauth-scopes")
            if (
                scopes
                and held is not None
                and not set(scopes) & {s.strip() for s in held.split(",")}
            ):
                raise GitHubError(
                    f"{subject}: GitHub refused it because the token has no "
                    f"{' or '.join(scopes)} scope (it has: {held or 'none'}). "
                    f"Use a token with that scope in GITHUB_TOKEN."
                ) from error
            if status == 404:
                raise GitHubError(f"{subject} does not exist") from error
            if status in (401, 403):
                raise GitHubError(f"GitHub refused the token (HTTP {status})") from error
            if status in (405, 409, 422):
                raise GitHubError(f"GitHub rejected the request for {subject}: {error}") from error
            raise GitHubError(f"GitHub answered HTTP {status} for {subject}") from error
