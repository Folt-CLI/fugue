"""Global GitHub explorer across all repos, Projects v2, tickets, PRs, and local checkouts."""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import pygit2
from githubkit import GitHub as GithubKitClient
from githubkit.exception import RequestFailed
from pydantic import SecretStr

from backend.database import WebStore
from backend.models import (
    GithubProjectFieldSummary,
    GithubProjectSummary,
    GithubPullSummary,
    GithubRepoSummary,
    GithubTicketSummary,
    GithubViewerSummary,
    WorkspaceRecord,
    utc_now_iso,
)
from fugue.config import GithubConfig
from fugue.core.github import Github as CoreGithub
from fugue.core.gitops import Repository
from fugue.core.work.route import Route
from fugue.errors import GitHubError, RepositoryError

PROJECTS_QUERY = """
query {
  viewer {
    login
    projectsV2(first: 40, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        id
        number
        title
        shortDescription
        closed
        url
        items(first: 1) { totalCount }
        fields(first: 30) {
          nodes {
            ... on ProjectV2Field {
              id
              name
              dataType
            }
            ... on ProjectV2SingleSelectField {
              id
              name
              dataType
              options { name }
            }
          }
        }
      }
    }
    organizations(first: 25) {
      nodes {
        login
        projectsV2(first: 40, orderBy: {field: UPDATED_AT, direction: DESC}) {
          nodes {
            id
            number
            title
            shortDescription
            closed
            url
            items(first: 1) { totalCount }
            fields(first: 30) {
              nodes {
                ... on ProjectV2Field {
                  id
                  name
                  dataType
                }
                ... on ProjectV2SingleSelectField {
                  id
                  name
                  dataType
                  options { name }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""

PROJECT_ITEMS_QUERY = """
query($projectId: ID!, $first: Int!) {
  node(id: $projectId) {
    ... on ProjectV2 {
      id
      title
      items(first: $first) {
        nodes {
          id
          fieldValues(first: 20) {
            nodes {
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field { ... on ProjectV2FieldCommon { name } }
              }
              ... on ProjectV2ItemFieldTextValue {
                text
                field { ... on ProjectV2FieldCommon { name } }
              }
              ... on ProjectV2ItemFieldNumberValue {
                number
                field { ... on ProjectV2FieldCommon { name } }
              }
              ... on ProjectV2ItemFieldIterationValue {
                title
                field { ... on ProjectV2FieldCommon { name } }
              }
            }
          }
          content {
            __typename
            ... on Issue {
              number
              title
              body
              state
              url
              updatedAt
              comments { totalCount }
              author { login }
              issueType { name }
              labels(first: 15) { nodes { name } }
              assignees(first: 10) { nodes { login } }
              repository { nameWithOwner }
            }
          }
        }
      }
    }
  }
}
"""


def _tier_for(issue_type: str) -> str:
    tier = Route.TIERS.get(issue_type)
    return tier.value if tier is not None else ""


class GlobalGithubService:
    """Direct global GitHub access across all user/org repos, Projects v2, tickets, and PRs."""

    def __init__(self, store: WebStore, *, api_url: str = "https://api.github.com") -> None:
        self._store = store
        self._api_url = os.environ.get("GITHUB_API_URL", api_url)
        self._runtime_token: str | None = None
        self._cached_gh_token: str | None = None
        self._gh_checked = False
        self._viewer_login: str | None = None

    def set_runtime_token(self, token: str | None) -> None:
        self._runtime_token = token.strip() if token else None
        self._viewer_login = None

    def resolve_token(self) -> tuple[str | None, str]:
        if self._runtime_token:
            return self._runtime_token, "session"
        env_token = os.environ.get("GITHUB_TOKEN", "").strip()
        if env_token:
            return env_token, "env:GITHUB_TOKEN"
        gh_env = os.environ.get("GH_TOKEN", "").strip()
        if gh_env:
            return gh_env, "env:GH_TOKEN"
        if not self._gh_checked:
            self._gh_checked = True
            try:
                proc = subprocess.run(
                    ["gh", "auth", "token"],
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    self._cached_gh_token = proc.stdout.strip()
            except (OSError, subprocess.SubprocessError):
                self._cached_gh_token = None
        if self._cached_gh_token:
            return self._cached_gh_token, "gh-cli"
        return None, "none"

    def _client(self) -> GithubKitClient[Any]:
        token, _ = self.resolve_token()
        if not token:
            raise GitHubError(
                "No GitHub token found. Set GITHUB_TOKEN or authenticate with `gh auth login`."
            )
        return GithubKitClient(token, base_url=self._api_url, auto_retry=True)

    def build_core_github(
        self, workspace_path: Path, *, project_number: int | None = None
    ) -> CoreGithub:
        """Build a genuine `fugue.core.github.Github` bound to any local checkout."""
        token, _ = self.resolve_token()
        if not token:
            raise GitHubError(
                "No GitHub token found. Set GITHUB_TOKEN or authenticate with `gh auth login`."
            )
        repo = Repository.discover(workspace_path)
        config = GithubConfig(
            token=SecretStr(token),
            api_url=self._api_url,
            project=project_number,
        )
        return CoreGithub(config=config, repository=repo)

    # ----- viewer & orgs -----

    async def viewer(self) -> GithubViewerSummary:
        token, source = self.resolve_token()
        if not token:
            return GithubViewerSummary(
                connected=False,
                token_source=source,
                error="No GitHub token detected (set GITHUB_TOKEN or run `gh auth login`).",
            )
        client = self._client()
        try:
            user_resp = await client.arequest("GET", "/user")
            user = user_resp.json()
            orgs_resp = await client.arequest("GET", "/user/orgs", params={"per_page": 100})
            orgs_data = orgs_resp.json() if isinstance(orgs_resp.json(), list) else []
            login = str(user.get("login", ""))
            self._viewer_login = login
            return GithubViewerSummary(
                connected=True,
                login=login,
                name=str(user.get("name") or login),
                avatar_url=str(user.get("avatar_url") or ""),
                orgs=[str(o["login"]) for o in orgs_data if isinstance(o, dict) and o.get("login")],
                token_source=source,
            )
        except Exception as exc:
            return GithubViewerSummary(connected=False, token_source=source, error=str(exc))

    # ----- repositories -----

    async def list_repos(self, *, limit: int = 100) -> list[GithubRepoSummary]:
        workspaces = {w.slug.lower(): w for w in await self._store.list_workspaces()}
        client = self._client()
        try:
            resp = await client.arequest(
                "GET",
                "/user/repos",
                params={
                    "affiliation": "owner,collaborator,organization_member",
                    "sort": "updated",
                    "direction": "desc",
                    "per_page": min(limit, 100),
                },
            )
            items = resp.json()
        except RequestFailed as exc:
            raise GitHubError(
                f"Failed to list repositories: HTTP {exc.response.status_code}"
            ) from exc

        repos: list[GithubRepoSummary] = []
        for raw in items:
            if not isinstance(raw, dict):
                continue
            slug = str(raw.get("full_name", ""))
            owner = str((raw.get("owner") or {}).get("login", ""))
            name = str(raw.get("name", ""))
            repos.append(
                GithubRepoSummary(
                    id=int(raw.get("id", 0)),
                    slug=slug,
                    owner=owner,
                    name=name,
                    description=str(raw.get("description") or ""),
                    private=bool(raw.get("private", False)),
                    default_branch=str(raw.get("default_branch") or "main"),
                    open_issues_count=int(raw.get("open_issues_count") or 0),
                    html_url=str(raw.get("html_url") or ""),
                    updated_at=str(raw.get("updated_at") or ""),
                    local_workspace=workspaces.get(slug.lower()),
                )
            )
        return repos

    # ----- projects v2 -----

    async def list_projects(self) -> list[GithubProjectSummary]:
        client = self._client()
        try:
            data = await client.async_graphql(PROJECTS_QUERY)
        except Exception as exc:
            raise GitHubError(f"Failed to query GitHub Projects v2: {exc}") from exc

        viewer = data.get("viewer") or {}
        viewer_login = str(viewer.get("login") or "")
        projects: list[GithubProjectSummary] = []

        def parse_nodes(
            nodes: list[Any], owner: str, owner_type: Literal["user", "organization"]
        ) -> None:
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                field_nodes = (node.get("fields") or {}).get("nodes") or []
                fields: list[GithubProjectFieldSummary] = []
                for f in field_nodes:
                    if not isinstance(f, dict) or not f.get("name"):
                        continue
                    opts = [
                        str(o.get("name"))
                        for o in (f.get("options") or [])
                        if isinstance(o, dict) and o.get("name")
                    ]
                    fields.append(
                        GithubProjectFieldSummary(
                            id=str(f.get("id") or ""),
                            name=str(f.get("name") or ""),
                            data_type=str(f.get("dataType") or ""),
                            options=opts,
                        )
                    )
                projects.append(
                    GithubProjectSummary(
                        id=str(node.get("id") or ""),
                        number=int(node.get("number") or 0),
                        title=str(node.get("title") or ""),
                        owner=owner,
                        owner_type=owner_type,
                        short_description=str(node.get("shortDescription") or ""),
                        closed=bool(node.get("closed", False)),
                        url=str(node.get("url") or ""),
                        item_count=int((node.get("items") or {}).get("totalCount") or 0),
                        fields=fields,
                    )
                )

        parse_nodes(((viewer.get("projectsV2") or {}).get("nodes") or []), viewer_login, "user")
        for org in (viewer.get("organizations") or {}).get("nodes") or []:
            if not isinstance(org, dict):
                continue
            org_login = str(org.get("login") or "")
            parse_nodes(
                ((org.get("projectsV2") or {}).get("nodes") or []), org_login, "organization"
            )
        return projects

    async def list_project_items(
        self, project_id: str, *, limit: int = 100
    ) -> list[GithubTicketSummary]:
        client = self._client()
        try:
            data = await client.async_graphql(
                PROJECT_ITEMS_QUERY, {"projectId": project_id, "first": min(limit, 100)}
            )
        except Exception as exc:
            raise GitHubError(f"Failed to query project items: {exc}") from exc

        node = data.get("node") or {}
        items_nodes = (node.get("items") or {}).get("nodes") or []
        tickets: list[GithubTicketSummary] = []
        for item in items_nodes:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if not isinstance(content, dict) or content.get("__typename") != "Issue":
                continue
            field_map: dict[str, str] = {}
            for fv in (item.get("fieldValues") or {}).get("nodes") or []:
                if not isinstance(fv, dict):
                    continue
                fname = str((fv.get("field") or {}).get("name") or "")
                if not fname:
                    continue
                val = fv.get("name") or fv.get("text") or fv.get("title") or fv.get("number")
                if val is not None:
                    field_map[fname] = str(val)
            issue_type = str((content.get("issueType") or {}).get("name") or "")
            repo_slug = str((content.get("repository") or {}).get("nameWithOwner") or "")
            labels = [
                str(lb.get("name"))
                for lb in ((content.get("labels") or {}).get("nodes") or [])
                if isinstance(lb, dict) and lb.get("name")
            ]
            assignees = [
                str(a.get("login"))
                for a in ((content.get("assignees") or {}).get("nodes") or [])
                if isinstance(a, dict) and a.get("login")
            ]
            tickets.append(
                GithubTicketSummary(
                    number=int(content.get("number") or 0),
                    repo=repo_slug,
                    title=str(content.get("title") or ""),
                    body=str(content.get("body") or ""),
                    state=str(content.get("state") or "OPEN").lower(),
                    issue_type=issue_type,
                    labels=labels,
                    assignees=assignees,
                    author=str((content.get("author") or {}).get("login") or ""),
                    comments=int((content.get("comments") or {}).get("totalCount") or 0),
                    url=str(content.get("url") or ""),
                    updated_at=str(content.get("updatedAt") or ""),
                    project_fields=field_map,
                    tier=_tier_for(issue_type),
                )
            )
        return tickets

    # ----- global & per-repo tickets -----

    async def list_tickets(
        self,
        *,
        repo: str | None = None,
        state: Literal["open", "closed", "all"] = "open",
        search: str = "",
        issue_type: str = "",
        limit: int = 60,
    ) -> list[GithubTicketSummary]:
        client = self._client()
        if repo:
            owner, _, name = repo.partition("/")
            if not owner or not name:
                raise GitHubError(f"Invalid repo slug {repo!r}; expected owner/repo")
            try:
                resp = await client.arequest(
                    "GET",
                    f"/repos/{owner}/{name}/issues",
                    params={
                        "state": state,
                        "sort": "updated",
                        "direction": "desc",
                        "per_page": min(limit, 100),
                    },
                )
                raw_items = resp.json()
            except RequestFailed as exc:
                raise GitHubError(
                    f"Failed to list issues for {repo}: HTTP {exc.response.status_code}"
                ) from exc
            tickets = [
                self._rest_issue_to_summary(item, repo)
                for item in raw_items
                if isinstance(item, dict) and "pull_request" not in item
            ]
        else:
            # Global search across all accessible repos (user + orgs)
            if not self._viewer_login:
                viewer = await self.viewer()
                if not viewer.connected:
                    raise GitHubError(viewer.error or "GitHub not connected")
            parts = ["is:issue"]
            if state != "all":
                parts.append(f"is:{state}")
            if search.strip():
                parts.append(search.strip())
            else:
                viewer_info = await self.viewer()
                scope_terms = [f"user:{viewer_info.login}"] + [
                    f"org:{org}" for org in viewer_info.orgs[:10]
                ]
                parts.extend(scope_terms)
            query = " ".join(parts)
            try:
                resp = await client.arequest(
                    "GET",
                    "/search/issues",
                    params={
                        "q": query,
                        "sort": "updated",
                        "order": "desc",
                        "per_page": min(limit, 100),
                    },
                )
                raw_items = (resp.json() or {}).get("items") or []
            except RequestFailed as exc:
                raise GitHubError(
                    f"Failed to search global issues: HTTP {exc.response.status_code}"
                ) from exc
            tickets = []
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                repo_url = str(item.get("repository_url") or "")
                slug = "/".join(repo_url.rstrip("/").split("/")[-2:]) if repo_url else ""
                tickets.append(self._rest_issue_to_summary(item, slug))

        if search.strip() and repo:
            needle = search.strip().lower()
            tickets = [
                t
                for t in tickets
                if needle in t.title.lower()
                or needle in f"#{t.number}"
                or any(needle in lb.lower() for lb in t.labels)
            ]
        if issue_type.strip():
            wanted = issue_type.strip().lower()
            tickets = [
                t for t in tickets if t.issue_type.lower() == wanted or t.tier.lower() == wanted
            ]
        return tickets[:limit]

    async def get_ticket_detail(self, repo: str, number: int) -> dict[str, Any]:
        owner, _, name = repo.partition("/")
        client = self._client()
        try:
            issue_resp = await client.arequest("GET", f"/repos/{owner}/{name}/issues/{number}")
            issue = issue_resp.json()
            comments_resp = await client.arequest(
                "GET", f"/repos/{owner}/{name}/issues/{number}/comments", params={"per_page": 50}
            )
            comments_raw = comments_resp.json()
        except RequestFailed as exc:
            raise GitHubError(
                f"Failed to read {repo}#{number}: HTTP {exc.response.status_code}"
            ) from exc

        sub_issues: list[dict[str, Any]] = []
        try:
            sub_resp = await client.arequest(
                "GET", f"/repos/{owner}/{name}/issues/{number}/sub_issues", params={"per_page": 50}
            )
            if sub_resp.status_code == 200 and isinstance(sub_resp.json(), list):
                sub_issues = [
                    self._rest_issue_to_summary(s, repo).model_dump()
                    for s in sub_resp.json()
                    if isinstance(s, dict)
                ]
        except Exception:
            sub_issues = []

        summary = self._rest_issue_to_summary(issue, repo)
        comments = [
            {
                "id": c.get("id"),
                "author": (c.get("user") or {}).get("login", ""),
                "body": c.get("body") or "",
                "created_at": c.get("created_at") or "",
                "url": c.get("html_url") or "",
            }
            for c in comments_raw
            if isinstance(c, dict)
        ]
        return {
            "ticket": summary.model_dump(),
            "comments": comments,
            "sub_issues": sub_issues,
        }

    async def comment_ticket(self, repo: str, number: int, body: str) -> dict[str, Any]:
        owner, _, name = repo.partition("/")
        client = self._client()
        try:
            resp = await client.arequest(
                "POST",
                f"/repos/{owner}/{name}/issues/{number}/comments",
                json={"body": body},
            )
            data = resp.json()
        except RequestFailed as exc:
            raise GitHubError(
                f"Failed to comment on {repo}#{number}: HTTP {exc.response.status_code}"
            ) from exc
        return {
            "id": data.get("id"),
            "author": (data.get("user") or {}).get("login", ""),
            "body": data.get("body") or "",
            "created_at": data.get("created_at") or "",
            "url": data.get("html_url") or "",
        }

    async def list_pulls(
        self,
        *,
        repo: str | None = None,
        state: Literal["open", "closed", "all"] = "open",
        limit: int = 40,
    ) -> list[GithubPullSummary]:
        client = self._client()
        if repo:
            owner, _, name = repo.partition("/")
            try:
                resp = await client.arequest(
                    "GET",
                    f"/repos/{owner}/{name}/pulls",
                    params={"state": state, "per_page": min(limit, 100)},
                )
                raw_pulls = resp.json()
            except RequestFailed as exc:
                raise GitHubError(
                    f"Failed to list PRs for {repo}: HTTP {exc.response.status_code}"
                ) from exc
            return [
                GithubPullSummary(
                    number=int(p.get("number") or 0),
                    repo=repo,
                    title=str(p.get("title") or ""),
                    state="merged" if p.get("merged_at") else str(p.get("state") or ""),
                    draft=bool(p.get("draft", False)),
                    head=str((p.get("head") or {}).get("ref") or ""),
                    base=str((p.get("base") or {}).get("ref") or ""),
                    sha=str((p.get("head") or {}).get("sha") or ""),
                    author=str((p.get("user") or {}).get("login") or ""),
                    url=str(p.get("html_url") or ""),
                    updated_at=str(p.get("updated_at") or ""),
                )
                for p in raw_pulls
                if isinstance(p, dict)
            ]

        viewer_info = await self.viewer()
        if not viewer_info.connected:
            raise GitHubError(viewer_info.error or "GitHub not connected")
        parts = ["is:pr"]
        if state != "all":
            parts.append(f"is:{state}")
        parts.append(f"user:{viewer_info.login}")
        for org in viewer_info.orgs[:10]:
            parts.append(f"org:{org}")
        try:
            resp = await client.arequest(
                "GET",
                "/search/issues",
                params={"q": " ".join(parts), "sort": "updated", "per_page": min(limit, 100)},
            )
            raw_items = (resp.json() or {}).get("items") or []
        except RequestFailed as exc:
            raise GitHubError(
                f"Failed to search global PRs: HTTP {exc.response.status_code}"
            ) from exc
        pulls: list[GithubPullSummary] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            repo_url = str(item.get("repository_url") or "")
            slug = "/".join(repo_url.rstrip("/").split("/")[-2:]) if repo_url else ""
            pulls.append(
                GithubPullSummary(
                    number=int(item.get("number") or 0),
                    repo=slug,
                    title=str(item.get("title") or ""),
                    state=str(item.get("state") or "open"),
                    draft=bool(item.get("draft", False)),
                    author=str((item.get("user") or {}).get("login") or ""),
                    url=str(item.get("html_url") or ""),
                    updated_at=str(item.get("updated_at") or ""),
                )
            )
        return pulls

    # ----- local workspaces & worktrees -----

    async def register_workspace(
        self, path_str: str, *, project_number: int | None = None, auto_discovered: bool = False
    ) -> WorkspaceRecord:
        path = Path(path_str).expanduser().resolve()
        repo = await asyncio.to_thread(Repository.discover, path)
        main_root = repo.main_root
        record = WorkspaceRecord(
            id=uuid4().hex[:12],
            slug=repo.slug,
            owner=repo.owner,
            name=repo.name,
            path=str(main_root),
            default_branch="develop",
            current_branch=repo.branch,
            project_number=project_number,
            auto_discovered=auto_discovered,
            last_seen_at=utc_now_iso(),
        )
        return await self._store.upsert_workspace(record)

    async def scan_workspaces(self, roots: list[str]) -> list[WorkspaceRecord]:
        found: list[WorkspaceRecord] = []
        seen_paths: set[str] = set()
        candidates: list[Path] = []
        for raw in roots:
            root = Path(raw).expanduser().resolve()
            if not root.exists():
                continue
            candidates.append(root)
            if root.is_dir():
                try:
                    for child in sorted(root.iterdir()):
                        if child.is_dir() and not child.name.startswith("."):
                            candidates.append(child)
                except OSError:
                    continue
        for candidate in candidates:
            try:
                repo = await asyncio.to_thread(Repository.discover, candidate)
            except RepositoryError:
                continue
            main_str = str(repo.main_root)
            if main_str in seen_paths:
                continue
            seen_paths.add(main_str)
            rec = await self.register_workspace(main_str, auto_discovered=True)
            found.append(rec)
        return found

    async def list_worktrees(self, workspace_path: str) -> list[dict[str, str]]:
        return await asyncio.to_thread(self._list_worktrees_sync, workspace_path)

    @staticmethod
    def _list_worktrees_sync(workspace_path: str) -> list[dict[str, str]]:
        root = Path(workspace_path).expanduser().resolve()
        try:
            repo = pygit2.Repository(str(root))
        except pygit2.GitError:
            return []
        result: list[dict[str, str]] = []
        head_branch = (
            "" if repo.head_is_unborn or repo.head_is_detached else str(repo.head.shorthand)
        )
        result.append({"name": "main", "path": str(root), "branch": head_branch, "is_main": "true"})
        for wt_name in repo.list_worktrees():
            try:
                wt = repo.lookup_worktree(wt_name)
                wt_path = Path(wt.path)
                branch = ""
                if wt_path.exists():
                    wt_repo = pygit2.Repository(str(wt_path))
                    if not wt_repo.head_is_unborn and not wt_repo.head_is_detached:
                        branch = str(wt_repo.head.shorthand)
                result.append(
                    {
                        "name": wt_name,
                        "path": str(wt_path),
                        "branch": branch,
                        "is_main": "false",
                    }
                )
            except pygit2.GitError:
                continue
        return result

    @staticmethod
    def _rest_issue_to_summary(raw: dict[str, Any], repo_slug: str) -> GithubTicketSummary:
        raw_labels = raw.get("labels") or []
        labels = [str(lb.get("name") if isinstance(lb, dict) else lb) for lb in raw_labels if lb]
        issue_type_obj = raw.get("type")
        issue_type = (
            str(issue_type_obj.get("name") or "") if isinstance(issue_type_obj, dict) else ""
        )
        assignees = [
            str(a.get("login"))
            for a in (raw.get("assignees") or [])
            if isinstance(a, dict) and a.get("login")
        ]
        return GithubTicketSummary(
            number=int(raw.get("number") or 0),
            repo=repo_slug,
            title=str(raw.get("title") or ""),
            body=str(raw.get("body") or ""),
            state=str(raw.get("state") or "open"),
            issue_type=issue_type,
            labels=labels,
            assignees=assignees,
            author=str((raw.get("user") or {}).get("login") or ""),
            comments=int(raw.get("comments") or 0),
            url=str(raw.get("html_url") or ""),
            updated_at=str(raw.get("updated_at") or ""),
            tier=_tier_for(issue_type),
        )
