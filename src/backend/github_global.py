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
    GithubIssueRef,
    GithubProjectFieldSummary,
    GithubProjectSummary,
    GithubPullSummary,
    GithubRepoSummary,
    GithubTicketRelationNode,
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


REPO_TICKET_TREE_QUERY = """
query($owner: String!, $name: String!, $states: [IssueState!], $first: Int!) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    issues(first: $first, states: $states, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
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
        parent {
          number
          title
          state
          repository { nameWithOwner }
          issueType { name }
        }
        subIssues(first: 50) {
          nodes {
            number
            title
            state
            repository { nameWithOwner }
            issueType { name }
          }
        }
        blockedBy(first: 25) {
          nodes {
            number
            title
            state
            repository { nameWithOwner }
            issueType { name }
          }
        }
        blocking(first: 25) {
          nodes {
            number
            title
            state
            repository { nameWithOwner }
            issueType { name }
          }
        }
        projectItems(first: 5) {
          nodes {
            fieldValues(first: 15) {
              nodes {
                ... on ProjectV2ItemFieldSingleSelectValue {
                  name
                  field { ... on ProjectV2FieldCommon { name } }
                }
                ... on ProjectV2ItemFieldTextValue {
                  text
                  field { ... on ProjectV2FieldCommon { name } }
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

REPO_TICKET_HIERARCHY_QUERY = """
query($owner: String!, $name: String!, $states: [IssueState!], $first: Int!) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    issues(first: $first, states: $states, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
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
        parent {
          number
          title
          state
          repository { nameWithOwner }
          issueType { name }
        }
        subIssues(first: 50) {
          nodes {
            number
            title
            state
            repository { nameWithOwner }
            issueType { name }
          }
        }
        projectItems(first: 5) {
          nodes {
            fieldValues(first: 15) {
              nodes {
                ... on ProjectV2ItemFieldSingleSelectValue {
                  name
                  field { ... on ProjectV2FieldCommon { name } }
                }
                ... on ProjectV2ItemFieldTextValue {
                  text
                  field { ... on ProjectV2FieldCommon { name } }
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


def build_ticket_tree(
    nodes: list[GithubTicketRelationNode],
    *,
    mode: Literal["hierarchy", "dependencies"] = "hierarchy",
) -> dict[str, Any]:
    """Assemble cycle-safe nested tree roots and directed relationship edges from ticket nodes.

    - `hierarchy`: nests sub-issues beneath their native GitHub parent issue (Epic -> M -> units),
      retaining `blocked_by` / `blocking` dependency metadata on every node.
    - `dependencies`: nests blocked work items beneath their `blocked_by` prerequisites so
      execution order and critical-path chains are directly inspectable.
    """
    by_id: dict[str, GithubTicketRelationNode] = {n.id: n for n in nodes}
    children_map: dict[str, list[str]] = {n.id: [] for n in nodes}
    has_in_set_parent: set[str] = set()
    edges: list[dict[str, str]] = []
    edge_keys: set[tuple[str, str, str]] = set()

    def _add_edge(src: str, dst: str, kind: str) -> None:
        if src == dst or src not in by_id or dst not in by_id:
            return
        key = (src, dst, kind)
        if key not in edge_keys:
            edge_keys.add(key)
            edges.append({"id": f"{kind}:{src}->{dst}", "source": src, "target": dst, "kind": kind})

    for node in nodes:
        if node.parent is not None:
            pid = f"{node.parent.repo}#{node.parent.number}"
            _add_edge(pid, node.id, "parent")
            if mode == "hierarchy" and pid in by_id and pid != node.id:
                if node.id not in children_map[pid]:
                    children_map[pid].append(node.id)
                has_in_set_parent.add(node.id)
        for sub in node.sub_issues:
            sid = f"{sub.repo}#{sub.number}"
            _add_edge(node.id, sid, "parent")
            if mode == "hierarchy" and sid in by_id and sid != node.id:
                if sid not in children_map[node.id]:
                    children_map[node.id].append(sid)
                has_in_set_parent.add(sid)
        for blocker in node.blocked_by:
            bid = f"{blocker.repo}#{blocker.number}"
            _add_edge(bid, node.id, "blocks")
            if mode == "dependencies" and bid in by_id and bid != node.id:
                if node.id not in children_map[bid]:
                    children_map[bid].append(node.id)
                has_in_set_parent.add(node.id)
        for blocked in node.blocking:
            tid = f"{blocked.repo}#{blocked.number}"
            _add_edge(node.id, tid, "blocks")
            if mode == "dependencies" and tid in by_id and tid != node.id:
                if tid not in children_map[node.id]:
                    children_map[node.id].append(tid)
                has_in_set_parent.add(tid)

    # Sort children deterministically (open before closed, then ticket number ascending)
    def _sort_key(nid: str) -> tuple[int, str, int]:
        item = by_id[nid]
        return (0 if item.state == "open" else 1, item.repo.lower(), item.number)

    for kids in children_map.values():
        kids.sort(key=_sort_key)

    root_ids = [n.id for n in nodes if n.id not in has_in_set_parent]
    # Include nodes inside pure cycles so no ticket is ever hidden
    if not root_ids and nodes:
        root_ids = [nodes[0].id]

    def _root_sort_key(nid: str) -> tuple[int, int, str, int]:
        item = by_id[nid]
        is_epic = 0 if item.issue_type.lower() == "epic" else 1
        has_kids = 0 if children_map.get(nid) else 1
        return (is_epic, has_kids, item.repo.lower(), item.number)

    root_ids.sort(key=_root_sort_key)

    def _build_branch(nid: str, path: frozenset[str]) -> dict[str, Any]:
        item = by_id[nid]
        next_path = path | {nid}
        kids = [
            _build_branch(cid, next_path)
            for cid in children_map.get(nid, ())
            if cid not in next_path
        ]
        open_blockers = [b for b in item.blocked_by if b.state == "open"]
        sub_done = sum(1 for c in kids if c["ticket"]["state"] != "open")
        return {
            "id": nid,
            "ticket": item.model_dump(mode="json"),
            "open_blocker_count": len(open_blockers),
            "children_total": len(kids),
            "children_done": sub_done,
            "children": kids,
        }

    roots = [_build_branch(rid, frozenset()) for rid in root_ids]
    covered: set[str] = set()

    def _collect(branch: dict[str, Any]) -> None:
        covered.add(str(branch["id"]))
        for child in branch["children"]:
            _collect(child)

    for root in roots:
        _collect(root)

    for node in nodes:
        if node.id not in covered:
            roots.append(_build_branch(node.id, frozenset()))

    open_count = sum(1 for n in nodes if n.state == "open")
    blocked_count = sum(
        1 for n in nodes if n.state == "open" and any(b.state == "open" for b in n.blocked_by)
    )
    repos = sorted({n.repo for n in nodes})
    return {
        "mode": mode,
        "repos": repos,
        "nodes": [n.model_dump(mode="json") for n in nodes],
        "roots": roots,
        "edges": edges,
        "stats": {
            "total": len(nodes),
            "open": open_count,
            "blocked": blocked_count,
            "roots": len(roots),
            "edges": len(edges),
        },
    }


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

    async def get_ticket_tree(
        self,
        *,
        repo: str | None = None,
        state: Literal["open", "closed", "all"] = "open",
        mode: Literal["hierarchy", "dependencies"] = "hierarchy",
        limit: int = 80,
    ) -> dict[str, Any]:
        """Fetch GitHub work items with native parent/sub-issue and blocked_by/blocking links."""
        target_repos: list[str] = []
        if repo and repo.strip():
            target_repos = [repo.strip()]
        else:
            workspaces = await self._store.list_workspaces()
            target_repos = [ws.slug for ws in workspaces[:6]]
            if not target_repos:
                repos = await self.list_repos(limit=6)
                target_repos = [r.slug for r in repos[:5]]

        per_repo_limit = min(100, max(20, limit // max(1, len(target_repos))))
        all_nodes: list[GithubTicketRelationNode] = []
        for slug in target_repos:
            repo_nodes = await self._fetch_repo_ticket_relations(
                slug, state=state, limit=per_repo_limit
            )
            all_nodes.extend(repo_nodes)

        return build_ticket_tree(all_nodes[:limit], mode=mode)

    async def _fetch_repo_ticket_relations(
        self,
        repo: str,
        *,
        state: Literal["open", "closed", "all"],
        limit: int,
    ) -> list[GithubTicketRelationNode]:
        owner, _, name = repo.partition("/")
        if not owner or not name:
            raise GitHubError(f"Invalid repo slug {repo!r}; expected owner/repo")

        states = ["OPEN", "CLOSED"] if state == "all" else [state.upper()]
        client = self._client()
        variables = {"owner": owner, "name": name, "states": states, "first": min(limit, 100)}
        used_fallback_deps = False

        try:
            resp = await client.async_graphql(REPO_TICKET_TREE_QUERY, variables=variables)
            raw_issues = (((resp or {}).get("repository") or {}).get("issues") or {}).get(
                "nodes"
            ) or []
        except Exception:
            used_fallback_deps = True
            try:
                resp = await client.async_graphql(REPO_TICKET_HIERARCHY_QUERY, variables=variables)
                raw_issues = (((resp or {}).get("repository") or {}).get("issues") or {}).get(
                    "nodes"
                ) or []
            except Exception as exc:
                raise GitHubError(f"Failed to load issue relationships for {repo}: {exc}") from exc

        nodes: list[GithubTicketRelationNode] = []
        for raw in raw_issues:
            if not isinstance(raw, dict):
                continue
            nodes.append(self._graphql_issue_to_relation_node(raw, repo))

        if used_fallback_deps and nodes:
            sem = asyncio.Semaphore(6)

            async def _enrich_deps(node: GithubTicketRelationNode) -> GithubTicketRelationNode:
                async with sem:
                    blocked_by = await self._rest_dependencies(
                        owner, name, node.number, "blocked_by"
                    )
                    blocking = await self._rest_dependencies(owner, name, node.number, "blocking")
                    return node.model_copy(update={"blocked_by": blocked_by, "blocking": blocking})

            nodes = list(await asyncio.gather(*(_enrich_deps(n) for n in nodes[:40]))) + nodes[40:]

        return nodes

    async def _rest_dependencies(
        self,
        owner: str,
        name: str,
        number: int,
        direction: Literal["blocked_by", "blocking"],
    ) -> list[GithubIssueRef]:
        client = self._client()
        try:
            resp = await client.arequest(
                "GET",
                f"/repos/{owner}/{name}/issues/{number}/dependencies/{direction}",
                params={"per_page": 25},
            )
            data = resp.json()
        except Exception:
            return []
        if not isinstance(data, list):
            return []
        refs: list[GithubIssueRef] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            repo_url = str(item.get("repository_url") or "")
            slug = "/".join(repo_url.rstrip("/").split("/")[-2:]) if repo_url else f"{owner}/{name}"
            issue_type = str((item.get("type") or {}).get("name") or "")
            refs.append(
                GithubIssueRef(
                    repo=slug,
                    number=int(item.get("number") or 0),
                    title=str(item.get("title") or ""),
                    state=str(item.get("state") or "open").lower(),
                    issue_type=issue_type,
                )
            )
        return refs

    @staticmethod
    def _parse_graphql_ref(raw: Any, fallback_repo: str) -> GithubIssueRef | None:
        if not isinstance(raw, dict) or not raw.get("number"):
            return None
        slug = str((raw.get("repository") or {}).get("nameWithOwner") or fallback_repo)
        return GithubIssueRef(
            repo=slug,
            number=int(raw["number"]),
            title=str(raw.get("title") or ""),
            state=str(raw.get("state") or "OPEN").lower(),
            issue_type=str((raw.get("issueType") or {}).get("name") or ""),
        )

    def _graphql_issue_to_relation_node(
        self, raw: dict[str, Any], repo: str
    ) -> GithubTicketRelationNode:
        number = int(raw.get("number") or 0)
        issue_type = str((raw.get("issueType") or {}).get("name") or "")
        labels = [
            str(lb.get("name"))
            for lb in ((raw.get("labels") or {}).get("nodes") or [])
            if isinstance(lb, dict) and lb.get("name")
        ]
        assignees = [
            str(a.get("login"))
            for a in ((raw.get("assignees") or {}).get("nodes") or [])
            if isinstance(a, dict) and a.get("login")
        ]
        field_map: dict[str, str] = {}
        for item in (raw.get("projectItems") or {}).get("nodes") or []:
            if not isinstance(item, dict):
                continue
            for fv in (item.get("fieldValues") or {}).get("nodes") or []:
                if not isinstance(fv, dict):
                    continue
                fname = str((fv.get("field") or {}).get("name") or "")
                val = fv.get("name") or fv.get("text")
                if fname and val is not None:
                    field_map[fname] = str(val)

        parent_ref = self._parse_graphql_ref(raw.get("parent"), repo)
        sub_refs = [
            ref
            for item in ((raw.get("subIssues") or {}).get("nodes") or [])
            if (ref := self._parse_graphql_ref(item, repo)) is not None
        ]
        blocked_refs = [
            ref
            for item in ((raw.get("blockedBy") or {}).get("nodes") or [])
            if (ref := self._parse_graphql_ref(item, repo)) is not None
        ]
        blocking_refs = [
            ref
            for item in ((raw.get("blocking") or {}).get("nodes") or [])
            if (ref := self._parse_graphql_ref(item, repo)) is not None
        ]

        return GithubTicketRelationNode(
            id=f"{repo}#{number}",
            repo=repo,
            number=number,
            title=str(raw.get("title") or ""),
            body=str(raw.get("body") or ""),
            state=str(raw.get("state") or "OPEN").lower(),
            issue_type=issue_type,
            tier=_tier_for(issue_type),
            labels=labels,
            assignees=assignees,
            author=str((raw.get("author") or {}).get("login") or ""),
            comments=int((raw.get("comments") or {}).get("totalCount") or 0),
            url=str(raw.get("url") or ""),
            updated_at=str(raw.get("updatedAt") or ""),
            project_fields=field_map,
            parent=parent_ref,
            sub_issues=sub_refs,
            blocked_by=blocked_refs,
            blocking=blocking_refs,
        )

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

    @classmethod
    def _list_worktrees_sync(cls, workspace_path: str) -> list[dict[str, str]]:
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
                        "dirty": "true" if cls._is_dirty_sync(wt_path) else "false",
                    }
                )
            except pygit2.GitError:
                continue
        return result

    @staticmethod
    def _is_dirty_sync(directory: Path) -> bool:
        if not directory.is_dir():
            return False
        try:
            proc = subprocess.run(
                ["git", "-C", str(directory), "status", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=4.0,
                check=False,
            )
            return proc.returncode == 0 and bool(proc.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            return False

    async def prune_worktrees(
        self, repo_slug: str, *, remove_clean_merged: bool = True
    ) -> dict[str, Any]:
        """Safely prune stale git worktree refs and optionally remove clean merged worktrees."""
        ws = await self._store.get_workspace_by_slug(repo_slug)
        if ws is None:
            raise GitHubError(f"Workspace {repo_slug!r} is not registered.")
        return await asyncio.to_thread(
            self._prune_worktrees_sync, Path(ws.path), ws.default_branch, remove_clean_merged
        )

    @classmethod
    def _prune_worktrees_sync(
        cls, root: Path, default_branch: str, remove_clean_merged: bool
    ) -> dict[str, Any]:
        if not root.is_dir():
            return {"pruned_refs": False, "removed": [], "skipped": []}
        subprocess.run(
            ["git", "-C", str(root), "worktree", "prune"],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
        removed: list[str] = []
        skipped: list[dict[str, str]] = []
        if not remove_clean_merged:
            return {"pruned_refs": True, "removed": removed, "skipped": skipped}

        merged_proc = subprocess.run(
            ["git", "-C", str(root), "branch", "--merged", default_branch],
            capture_output=True,
            text=True,
            timeout=8.0,
            check=False,
        )
        merged_branches = {
            line.strip().lstrip("*+ ").strip()
            for line in merged_proc.stdout.splitlines()
            if line.strip()
        }

        for wt in cls._list_worktrees_sync(str(root)):
            if wt.get("is_main") == "true":
                continue
            wt_path = Path(wt["path"])
            branch = wt.get("branch", "")
            if cls._is_dirty_sync(wt_path):
                skipped.append({"path": str(wt_path), "reason": "dirty working tree"})
                continue
            if branch and branch not in merged_branches:
                skipped.append(
                    {
                        "path": str(wt_path),
                        "reason": f"branch {branch} not merged into {default_branch}",
                    }
                )
                continue
            rm_proc = subprocess.run(
                ["git", "-C", str(root), "worktree", "remove", str(wt_path)],
                capture_output=True,
                text=True,
                timeout=15.0,
                check=False,
            )
            if rm_proc.returncode == 0:
                removed.append(str(wt_path))
            else:
                skipped.append(
                    {"path": str(wt_path), "reason": rm_proc.stderr.strip() or "remove failed"}
                )
        return {"pruned_refs": True, "removed": removed, "skipped": skipped}

    async def get_pull_diff_and_comments(
        self, repo: str, pr_number: int
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Fetch PR changed files (with unified patches) and review comments from GitHub."""
        owner, _, name = repo.partition("/")
        if not owner or not name:
            return [], []
        client = self._client()
        files: list[dict[str, Any]] = []
        comments: list[dict[str, Any]] = []
        try:
            f_resp = await client.arequest(
                "GET",
                f"/repos/{owner}/{name}/pulls/{pr_number}/files",
                params={"per_page": 30},
            )
            if isinstance(f_resp.json(), list):
                files = [item for item in f_resp.json() if isinstance(item, dict)]
        except Exception:
            files = []
        try:
            c_resp = await client.arequest(
                "GET",
                f"/repos/{owner}/{name}/pulls/{pr_number}/comments",
                params={"per_page": 50},
            )
            if isinstance(c_resp.json(), list):
                for item in c_resp.json():
                    if not isinstance(item, dict):
                        continue
                    comments.append(
                        {
                            "id": f"gh-{item.get('id')}",
                            "file": str(item.get("path") or ""),
                            "line": int(item.get("line") or item.get("original_line") or 1),
                            "author": str((item.get("user") or {}).get("login") or "reviewer"),
                            "body": str(item.get("body") or ""),
                            "routed_to_implementer": False,
                            "created_at": str(item.get("created_at") or ""),
                        }
                    )
        except Exception:
            comments = []
        return files, comments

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
