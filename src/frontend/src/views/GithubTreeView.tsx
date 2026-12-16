import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  CircleDot,
  ExternalLink,
  FolderTree,
  GitFork,
  Link2,
  MessageSquare,
  Play,
  RefreshCw,
  Search,
  Send,
} from "lucide-react";
import { api } from "../api/client";
import { TicketDependencyGraph } from "../components/TicketDependencyGraph";
import { useOrchestrator } from "../state/OrchestratorContext";
import type {
  GithubRepoSummary,
  GithubTicketRelationNode,
  GithubTicketTreeResponse,
  GithubTreeBranch,
  SessionKind,
} from "../types/orchestrator";

function defaultFlowKind(ticket: GithubTicketRelationNode): SessionKind {
  const tier = ticket.tier.toLowerCase();
  const type = ticket.issue_type.toLowerCase();
  if (tier === "question" || type === "question") return "question";
  if (tier === "unit" || ["task", "test", "documentation"].includes(type)) return "unit";
  return "logic";
}

function collectBranchIds(branches: GithubTreeBranch[], out: Set<string>): void {
  for (const b of branches) {
    if (b.children.length > 0) out.add(b.id);
    collectBranchIds(b.children, out);
  }
}

function filterBranches(
  branches: GithubTreeBranch[],
  needle: string,
  blockedOnly: boolean,
): GithubTreeBranch[] {
  const result: GithubTreeBranch[] = [];
  for (const b of branches) {
    const filteredChildren = filterBranches(b.children, needle, blockedOnly);
    const t = b.ticket;
    const matchesNeedle =
      !needle ||
      t.title.toLowerCase().includes(needle) ||
      `#${t.number}`.includes(needle) ||
      t.repo.toLowerCase().includes(needle) ||
      t.issue_type.toLowerCase().includes(needle) ||
      t.labels.some((lb) => lb.toLowerCase().includes(needle));
    const matchesBlocked = !blockedOnly || b.open_blocker_count > 0;
    if ((matchesNeedle && matchesBlocked) || filteredChildren.length > 0) {
      result.push({ ...b, children: filteredChildren });
    }
  }
  return result;
}

export function GithubTreeView() {
  const { workspaces, viewer, launchSession } = useOrchestrator();
  const navigate = useNavigate();

  const [repos, setRepos] = useState<GithubRepoSummary[]>([]);
  const [selectedRepo, setSelectedRepo] = useState<string>("");
  const [stateFilter, setStateFilter] = useState<"open" | "closed" | "all">("open");
  const [treeMode, setTreeMode] = useState<"hierarchy" | "dependencies">("hierarchy");
  const [displayMode, setDisplayMode] = useState<"tree" | "graph">("tree");
  const [search, setSearch] = useState("");
  const [blockedOnly, setBlockedOnly] = useState(false);

  const [treeData, setTreeData] = useState<GithubTicketTreeResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const [commentBody, setCommentBody] = useState("");
  const [commentFeedback, setCommentFeedback] = useState<string | null>(null);
  const [launching, setLaunching] = useState(false);
  const [launchFeedback, setLaunchFeedback] = useState<string | null>(null);
  const [checkedIds, setCheckedIds] = useState<Set<string>>(() => new Set());
  const [batchFeedback, setBatchFeedback] = useState<string | null>(null);

  // Load accessible GitHub repositories for the repo selector
  useEffect(() => {
    void api
      .listRepos()
      .then((list) => {
        setRepos(list);
        setSelectedRepo((prev) => {
          if (prev) return prev;
          if (workspaces.length > 0) return workspaces[0].slug;
          return list[0]?.slug ?? "";
        });
      })
      .catch(() => {
        if (workspaces.length > 0) {
          setSelectedRepo((prev) => prev || workspaces[0].slug);
        }
      });
  }, [workspaces]);

  const loadTree = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.getTicketTree({
        repo: selectedRepo || undefined,
        state: stateFilter,
        mode: treeMode,
        limit: 120,
      });
      setTreeData(data);
      const allExpandable = new Set<string>();
      collectBranchIds(data.roots, allExpandable);
      setExpanded(allExpandable);
      setSelectedId((prev) => {
        if (prev && data.nodes.some((n) => n.id === prev)) return prev;
        return data.roots[0]?.id ?? data.nodes[0]?.id ?? null;
      });
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Failed to load GitHub ticket tree. Ensure GITHUB_TOKEN or `gh auth login` is active.",
      );
      setTreeData(null);
    } finally {
      setLoading(false);
    }
  }, [selectedRepo, stateFilter, treeMode]);

  useEffect(() => {
    void loadTree();
  }, [loadTree]);

  const nodesById = useMemo(() => {
    const map = new Map<string, GithubTicketRelationNode>();
    for (const n of treeData?.nodes ?? []) {
      map.set(n.id, n);
    }
    return map;
  }, [treeData]);

  const visibleRoots = useMemo(() => {
    if (!treeData) return [];
    return filterBranches(treeData.roots, search.trim().toLowerCase(), blockedOnly);
  }, [treeData, search, blockedOnly]);

  const selectedTicket = selectedId ? nodesById.get(selectedId) ?? null : null;

  const toggleExpand = (id: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const expandAll = () => {
    if (!treeData) return;
    const all = new Set<string>();
    collectBranchIds(treeData.roots, all);
    setExpanded(all);
  };

  const collapseAll = () => setExpanded(new Set());

  const jumpToIssue = (repo: string, number: number) => {
    const targetId = `${repo}#${number}`;
    if (nodesById.has(targetId)) {
      setSelectedId(targetId);
      expandAll();
    }
  };

  const toggleChecked = (id: string) => {
    setCheckedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleBatchLaunch = async (targets: GithubTicketRelationNode[]) => {
    if (targets.length === 0) return;
    setLaunching(true);
    setBatchFeedback(null);
    setLaunchFeedback(null);
    let started = 0;
    const errors: string[] = [];
    for (const ticket of targets) {
      try {
        await launchSession({
          kind: defaultFlowKind(ticket),
          repo: ticket.repo,
          ticket_number: ticket.number,
          ticket_title: ticket.title,
          issue_type: ticket.issue_type,
          auto: false,
          simulation: false,
        });
        started += 1;
      } catch (err) {
        errors.push(`#${ticket.number}: ${err instanceof Error ? err.message : "failed"}`);
      }
    }
    setCheckedIds(new Set());
    setBatchFeedback(
      `Started ${started} of ${targets.length} run${targets.length === 1 ? "" : "s"}${
        errors.length > 0 ? ` (${errors.join("; ")})` : "."
      }`,
    );
    setLaunching(false);
  };

  const selectedUnblockedChildren = useMemo(() => {
    if (!selectedTicket) return [];
    const results: GithubTicketRelationNode[] = [];
    for (const sub of selectedTicket.sub_issues) {
      const full = nodesById.get(`${sub.repo}#${sub.number}`);
      if (
        full &&
        full.state === "open" &&
        !full.blocked_by.some((b) => b.state === "open")
      ) {
        results.push(full);
      }
    }
    return results;
  }, [selectedTicket, nodesById]);

  const handleStartRun = async (ticket: GithubTicketRelationNode) => {
    setLaunching(true);
    setLaunchFeedback(null);
    try {
      const created = await launchSession({
        kind: defaultFlowKind(ticket),
        repo: ticket.repo,
        ticket_number: ticket.number,
        ticket_title: ticket.title,
        issue_type: ticket.issue_type,
        auto: false,
        simulation: false,
      });
      navigate(`/runs/${created.id}`);
    } catch (err) {
      setLaunchFeedback(err instanceof Error ? err.message : "Failed to start run.");
    } finally {
      setLaunching(false);
    }
  };

  const handleComment = async () => {
    if (!selectedTicket || !commentBody.trim()) return;
    setCommentFeedback(null);
    try {
      await api.commentTicket(selectedTicket.repo, selectedTicket.number, commentBody.trim());
      setCommentBody("");
      setCommentFeedback("Comment posted to GitHub.");
    } catch (err) {
      setCommentFeedback(err instanceof Error ? err.message : "Failed to post comment.");
    }
  };

  const repoOptions = useMemo(() => {
    const seen = new Set<string>();
    const list: string[] = [];
    for (const ws of workspaces) {
      if (!seen.has(ws.slug)) {
        seen.add(ws.slug);
        list.push(ws.slug);
      }
    }
    for (const r of repos) {
      if (!seen.has(r.slug)) {
        seen.add(r.slug);
        list.push(r.slug);
      }
    }
    return list;
  }, [workspaces, repos]);

  const renderBranch = (branch: GithubTreeBranch, depth: number) => {
    const t = branch.ticket;
    const hasKids = branch.children.length > 0;
    const isExpanded = expanded.has(branch.id);
    const isSelected = selectedId === branch.id;
    const isClosed = t.state !== "open";
    const statusField = t.project_fields.Status;
    const sizeField = t.project_fields.Size;

    return (
      <div key={`${depth}-${branch.id}`} className="gh-tree-branch">
        <div
          className={`gh-tree-row ${isSelected ? "selected" : ""} ${
            branch.open_blocker_count > 0 && !isClosed ? "blocked" : ""
          }`}
          style={{ paddingLeft: 10 + depth * 24 }}
          onClick={() => setSelectedId(branch.id)}
        >
          {depth > 0 && <span className="gh-tree-elbow" style={{ left: 10 + (depth - 1) * 24 + 8 }} />}

          <button
            type="button"
            className="gh-tree-chevron"
            aria-label={isExpanded ? "Collapse" : "Expand"}
            disabled={!hasKids}
            onClick={(e) => {
              e.stopPropagation();
              if (hasKids) toggleExpand(branch.id);
            }}
          >
            {hasKids ? (
              isExpanded ? (
                <ChevronDown size={14} />
              ) : (
                <ChevronRight size={14} />
              )
            ) : (
              <span className="gh-tree-leaf-dot" />
            )}
          </button>

          <input
            type="checkbox"
            checked={checkedIds.has(branch.id)}
            onChange={() => toggleChecked(branch.id)}
            onClick={(e) => e.stopPropagation()}
            aria-label={`Select #${t.number}`}
            style={{ cursor: "pointer", accentColor: "var(--state-running)", flexShrink: 0 }}
          />

          {isClosed ? (
            <CheckCircle2 size={14} style={{ color: "var(--state-done)", flexShrink: 0 }} />
          ) : branch.open_blocker_count > 0 ? (
            <AlertTriangle size={14} style={{ color: "var(--state-waiting)", flexShrink: 0 }} />
          ) : (
            <CircleDot size={14} style={{ color: "var(--state-running)", flexShrink: 0 }} />
          )}

          <span className="mono" style={{ fontSize: 12, fontWeight: 600, color: "var(--state-running)", flexShrink: 0 }}>
            #{t.number}
          </span>

          <span
            className="truncate"
            style={{
              fontWeight: hasKids ? 600 : 500,
              fontSize: 13,
              flex: 1,
              minWidth: 0,
              textDecoration: isClosed ? "line-through" : undefined,
              opacity: isClosed ? 0.72 : 1,
            }}
            title={t.title}
          >
            {t.title}
          </span>

          {/* Relationship & status pills */}
          <div className="row" style={{ gap: 6, flexShrink: 0, flexWrap: "nowrap" }}>
            {t.issue_type && <span className="badge idle">{t.issue_type}</span>}
            {sizeField && <span className="badge idle">{sizeField}</span>}
            {statusField && <span className="badge running">{statusField}</span>}

            {branch.children_total > 0 && (
              <span className="badge done" title="Completed / total sub-items">
                {branch.children_done}/{branch.children_total}
              </span>
            )}

            {t.blocked_by.slice(0, 2).map((b) => (
              <button
                key={`bb-${b.repo}#${b.number}`}
                type="button"
                className={`badge ${b.state === "open" ? "waiting" : "idle"}`}
                style={{ cursor: "pointer" }}
                title={`Blocked by ${b.repo}#${b.number}: ${b.title}`}
                onClick={(e) => {
                  e.stopPropagation();
                  jumpToIssue(b.repo, b.number);
                }}
              >
                <Link2 size={10} /> blocked by #{b.number}
              </button>
            ))}

            {t.blocking.length > 0 && (
              <span
                className="badge idle"
                title={`Blocks ${t.blocking.map((x) => `#${x.number}`).join(", ")}`}
              >
                blocks {t.blocking.length}
              </span>
            )}
          </div>
        </div>

        {hasKids && isExpanded && (
          <div className="gh-tree-children" style={{ ["--tree-indent" as string]: `${10 + depth * 24 + 8}px` }}>
            {branch.children.map((child) => renderBranch(child, depth + 1))}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="panel" style={{ flex: 1 }}>
      {/* Header */}
      <div className="panel-header" style={{ flexWrap: "wrap" }}>
        <div className="panel-title">
          <FolderTree size={15} /> GitHub Work Items — Dependency & Relationship Tree
          {treeData && (
            <span className="badge idle">
              {treeData.stats.total} items · {treeData.stats.blocked} blocked
            </span>
          )}
        </div>

        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          {checkedIds.size > 0 && (
            <button
              type="button"
              className="btn approve sm"
              disabled={launching}
              onClick={() => {
                const chosen = Array.from(checkedIds)
                  .map((id) => nodesById.get(id))
                  .filter((x): x is GithubTicketRelationNode => Boolean(x));
                void handleBatchLaunch(chosen);
              }}
            >
              <Play size={12} /> Start Selected ({checkedIds.size})
            </button>
          )}
          <div className="row" style={{ gap: 4 }}>
            <button
              type="button"
              className={`btn sm ${displayMode === "tree" ? "primary" : ""}`}
              onClick={() => setDisplayMode("tree")}
            >
              <FolderTree size={12} /> Tree View
            </button>
            <button
              type="button"
              className={`btn sm ${displayMode === "graph" ? "primary" : ""}`}
              onClick={() => setDisplayMode("graph")}
            >
              <GitFork size={12} /> Dependency Graph
            </button>
          </div>

          <button
            type="button"
            className="btn sm"
            onClick={() => void loadTree()}
            disabled={loading}
          >
            <RefreshCw size={12} /> Refresh
          </button>
        </div>
      </div>

      {/* Filter & Relationship Mode Toolbar */}
      <div
        className="between"
        style={{
          padding: "8px 14px",
          borderBottom: "1px solid var(--border-subtle)",
          background: "var(--bg-elevated)",
          flexWrap: "wrap",
          gap: 10,
        }}
      >
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          <select
            className="field-input mono"
            style={{ width: "auto", minWidth: 210, padding: "5px 9px", fontSize: 12 }}
            value={selectedRepo}
            onChange={(e) => setSelectedRepo(e.target.value)}
            aria-label="Repository filter"
          >
            <option value="">All local workspaces</option>
            {repoOptions.map((slug) => (
              <option key={slug} value={slug}>
                {slug}
              </option>
            ))}
          </select>

          <select
            className="field-input"
            style={{ width: "auto", padding: "5px 9px", fontSize: 12.5 }}
            value={stateFilter}
            onChange={(e) => setStateFilter(e.target.value as "open" | "closed" | "all")}
            aria-label="Issue state filter"
          >
            <option value="open">Open issues</option>
            <option value="all">Open + Closed</option>
            <option value="closed">Closed issues</option>
          </select>

          <div className="row" style={{ gap: 4 }}>
            <button
              type="button"
              className={`btn sm ${treeMode === "hierarchy" ? "primary" : ""}`}
              onClick={() => setTreeMode("hierarchy")}
              title="Nest sub-issues under their native GitHub parent issue"
            >
              Parent → Sub-issues
            </button>
            <button
              type="button"
              className={`btn sm ${treeMode === "dependencies" ? "primary" : ""}`}
              onClick={() => setTreeMode("dependencies")}
              title="Nest blocked issues under their blocking prerequisites"
            >
              Blocker → Blocked
            </button>
          </div>

          <button
            type="button"
            className={`btn sm ${blockedOnly ? "warn" : ""}`}
            onClick={() => setBlockedOnly((v) => !v)}
          >
            <AlertTriangle size={12} /> Blocked only
          </button>
        </div>

        <div className="row" style={{ gap: 6 }}>
          <div className="row" style={{ position: "relative" }}>
            <Search
              size={13}
              className="muted"
              style={{ position: "absolute", left: 9, pointerEvents: "none" }}
            />
            <input
              className="field-input"
              style={{ paddingLeft: 28, width: 200, paddingTop: 5, paddingBottom: 5, fontSize: 12.5 }}
              placeholder="Filter #ticket or title…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          {displayMode === "tree" && (
            <>
              <button type="button" className="btn ghost sm" onClick={expandAll}>
                Expand all
              </button>
              <button type="button" className="btn ghost sm" onClick={collapseAll}>
                Collapse all
              </button>
            </>
          )}
        </div>
      </div>

      {/* Split Workspace: Tree/Graph on left + Selected Ticket Inspector on right */}
      {batchFeedback && (
        <div
          className="between"
          style={{
            padding: "8px 14px",
            borderBottom: "1px solid var(--border-subtle)",
            background: "var(--state-running-bg)",
            color: "var(--text-primary)",
            fontSize: 12.5,
          }}
        >
          <span>{batchFeedback}</span>
          <button type="button" className="btn ghost sm" onClick={() => setBatchFeedback(null)}>
            Dismiss
          </button>
        </div>
      )}
      <div className="gh-workspace">
        <div className="gh-tree-pane">
          {error ? (
            <div
              className="card"
              style={{
                margin: 14,
                borderLeft: "3px solid var(--state-failed)",
                color: "var(--state-failed)",
                fontSize: 13,
              }}
            >
              {error}
              {!viewer?.connected && (
                <div className="secondary" style={{ marginTop: 6 }}>
                  Authenticate locally with <code>gh auth login</code> or export{" "}
                  <code>GITHUB_TOKEN</code>, then click Refresh.
                </div>
              )}
            </div>
          ) : loading ? (
            <div className="muted" style={{ padding: 24, textAlign: "center", fontSize: 13 }}>
              Loading GitHub parent/sub-issue & dependency relationships…
            </div>
          ) : displayMode === "graph" ? (
            <div style={{ padding: 12, height: "100%", display: "flex", flexDirection: "column" }}>
              {treeData && treeData.nodes.length > 0 ? (
                <TicketDependencyGraph
                  tickets={treeData.nodes}
                  edges={treeData.edges}
                  selectedId={selectedId}
                  onSelect={setSelectedId}
                />
              ) : (
                <div className="card muted" style={{ padding: 24, textAlign: "center" }}>
                  No work items match the current filter.
                </div>
              )}
            </div>
          ) : visibleRoots.length === 0 ? (
            <div className="card muted" style={{ margin: 14, padding: 24, textAlign: "center" }}>
              No GitHub work items match the current filter.
            </div>
          ) : (
            <div className="gh-tree-list">
              {visibleRoots.map((root) => renderBranch(root, 0))}
            </div>
          )}
        </div>

        {/* Right Detail Inspector */}
        <aside className="gh-inspector" aria-label="Selected GitHub work item">
          {!selectedTicket ? (
            <div className="muted" style={{ padding: 20, fontSize: 13 }}>
              Select any ticket in the tree to inspect its relationships, dependencies, and launch a
              Fugue run.
            </div>
          ) : (
            <div className="col" style={{ gap: 14, padding: 16 }}>
              <div className="between">
                <span className="mono" style={{ fontSize: 12.5, fontWeight: 600, color: "var(--state-running)" }}>
                  {selectedTicket.repo}#{selectedTicket.number}
                </span>
                <div className="row" style={{ gap: 6 }}>
                  {selectedTicket.url && (
                    <a
                      href={selectedTicket.url}
                      target="_blank"
                      rel="noreferrer"
                      className="btn ghost sm"
                      style={{ textDecoration: "none" }}
                    >
                      GitHub <ExternalLink size={12} />
                    </a>
                  )}
                  <button
                    type="button"
                    className="btn primary sm"
                    disabled={launching}
                    onClick={() => void handleStartRun(selectedTicket)}
                  >
                    <Play size={12} /> {launching ? "Starting…" : "Start Run"}
                  </button>
                </div>
              </div>

              {selectedUnblockedChildren.length > 0 && (
                <button
                  type="button"
                  className="btn approve sm"
                  disabled={launching}
                  onClick={() => void handleBatchLaunch(selectedUnblockedChildren)}
                  title="Launch all open sub-issues with zero open blockers"
                >
                  <Play size={12} /> Run {selectedUnblockedChildren.length} Unblocked Sub-issue
                  {selectedUnblockedChildren.length === 1 ? "" : "s"}
                </button>
              )}

              <div style={{ fontSize: 16, fontWeight: 600, lineHeight: 1.35 }}>
                {selectedTicket.title}
              </div>

              {launchFeedback && (
                <div
                  className="card"
                  style={{
                    borderLeft: "3px solid var(--state-failed)",
                    color: "var(--state-failed)",
                    fontSize: 12.5,
                  }}
                >
                  {launchFeedback}
                </div>
              )}

              <div className="row" style={{ flexWrap: "wrap", gap: 6 }}>
                <span className={`badge ${selectedTicket.state === "open" ? "running" : "done"}`}>
                  {selectedTicket.state}
                </span>
                {selectedTicket.issue_type && (
                  <span className="badge idle">{selectedTicket.issue_type}</span>
                )}
                {Object.entries(selectedTicket.project_fields).map(([k, v]) => (
                  <span key={k} className="badge idle">
                    {k}: {v}
                  </span>
                ))}
              </div>

              {/* Relationships Card */}
              <div className="card col" style={{ gap: 10 }}>
                <div style={{ fontSize: 12, fontWeight: 600 }} className="muted">
                  Relationships & Dependencies
                </div>

                <div className="col" style={{ gap: 4 }}>
                  <span className="muted" style={{ fontSize: 11.5 }}>
                    Parent
                  </span>
                  {selectedTicket.parent ? (
                    <button
                      type="button"
                      className="btn sm"
                      style={{ justifyContent: "flex-start" }}
                      onClick={() =>
                        jumpToIssue(selectedTicket.parent!.repo, selectedTicket.parent!.number)
                      }
                    >
                      <span className="mono">#{selectedTicket.parent.number}</span>
                      <span className="truncate">{selectedTicket.parent.title}</span>
                    </button>
                  ) : (
                    <span className="muted" style={{ fontSize: 12.5 }}>
                      Top-level (no parent)
                    </span>
                  )}
                </div>

                <div className="col" style={{ gap: 4 }}>
                  <span className="muted" style={{ fontSize: 11.5 }}>
                    Blocked by ({selectedTicket.blocked_by.length})
                  </span>
                  {selectedTicket.blocked_by.length === 0 ? (
                    <span className="muted" style={{ fontSize: 12.5 }}>
                      No blockers
                    </span>
                  ) : (
                    selectedTicket.blocked_by.map((b) => (
                      <button
                        key={`in-bb-${b.repo}#${b.number}`}
                        type="button"
                        className={`btn sm ${b.state === "open" ? "warn" : ""}`}
                        style={{ justifyContent: "flex-start" }}
                        onClick={() => jumpToIssue(b.repo, b.number)}
                      >
                        <span className="mono">#{b.number}</span>
                        <span className="truncate">{b.title || b.repo}</span>
                      </button>
                    ))
                  )}
                </div>

                <div className="col" style={{ gap: 4 }}>
                  <span className="muted" style={{ fontSize: 11.5 }}>
                    Blocks ({selectedTicket.blocking.length})
                  </span>
                  {selectedTicket.blocking.length === 0 ? (
                    <span className="muted" style={{ fontSize: 12.5 }}>
                      Does not block other issues
                    </span>
                  ) : (
                    selectedTicket.blocking.map((b) => (
                      <button
                        key={`in-bl-${b.repo}#${b.number}`}
                        type="button"
                        className="btn sm"
                        style={{ justifyContent: "flex-start" }}
                        onClick={() => jumpToIssue(b.repo, b.number)}
                      >
                        <span className="mono">#{b.number}</span>
                        <span className="truncate">{b.title || b.repo}</span>
                      </button>
                    ))
                  )}
                </div>

                {selectedTicket.sub_issues.length > 0 && (
                  <div className="col" style={{ gap: 4 }}>
                    <span className="muted" style={{ fontSize: 11.5 }}>
                      Sub-issues ({selectedTicket.sub_issues.length})
                    </span>
                    {selectedTicket.sub_issues.map((sub) => (
                      <button
                        key={`in-sub-${sub.repo}#${sub.number}`}
                        type="button"
                        className="btn sm"
                        style={{ justifyContent: "flex-start" }}
                        onClick={() => jumpToIssue(sub.repo, sub.number)}
                      >
                        <span className="mono">#{sub.number}</span>
                        <span className="truncate">{sub.title}</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {/* Description */}
              <div className="card col" style={{ gap: 6 }}>
                <div className="muted" style={{ fontSize: 12, fontWeight: 600 }}>
                  Description
                </div>
                <div
                  className="secondary"
                  style={{
                    fontSize: 12.5,
                    lineHeight: 1.55,
                    whiteSpace: "pre-wrap",
                    maxHeight: 240,
                    overflowY: "auto",
                  }}
                >
                  {selectedTicket.body || "No description provided."}
                </div>
              </div>

              {/* Quick GitHub Comment */}
              <div className="col" style={{ gap: 6 }}>
                <div className="row muted" style={{ fontSize: 12, fontWeight: 600 }}>
                  <MessageSquare size={12} /> Comment on GitHub
                </div>
                <div className="row" style={{ gap: 6 }}>
                  <input
                    className="field-input"
                    placeholder={`Add a comment to #${selectedTicket.number}…`}
                    value={commentBody}
                    onChange={(e) => setCommentBody(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && commentBody.trim()) {
                        void handleComment();
                      }
                    }}
                  />
                  <button
                    type="button"
                    className="btn primary sm"
                    disabled={!commentBody.trim()}
                    onClick={() => void handleComment()}
                  >
                    <Send size={12} /> Post
                  </button>
                </div>
                {commentFeedback && (
                  <div className="muted" style={{ fontSize: 12 }}>
                    {commentFeedback}
                  </div>
                )}
              </div>
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}
