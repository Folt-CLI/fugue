import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Inbox, OctagonX } from "lucide-react";
import type { DecisionKind } from "../types/orchestrator";
import { useOrchestrator } from "../state/OrchestratorContext";
import { DecisionCard } from "../components/DecisionCard";

const FILTERS: Array<{ id: "all" | DecisionKind; label: string }> = [
  { id: "all", label: "All" },
  { id: "merge_approval", label: "Merge Approvals" },
  { id: "solution_selection", label: "Solution Selections" },
  { id: "question", label: "Questions" },
  { id: "permission", label: "Permissions" },
];

export function DecisionInboxView() {
  const { decisions, sessions, loading, error, stopAllRuns } = useOrchestrator();
  const navigate = useNavigate();
  const [kindFilter, setKindFilter] = useState<"all" | DecisionKind>("all");
  const [showResolved, setShowResolved] = useState(false);
  const [focusedIdx, setFocusedIdx] = useState<number>(-1);

  const openDecisions = decisions.filter((d) => !d.resolved);
  const resolvedDecisions = decisions.filter((d) => d.resolved);
  const visible = (showResolved ? decisions : openDecisions).filter(
    (d) => kindFilter === "all" || d.kind === kindFilter,
  );
  const activeRunCount = sessions.filter((s) =>
    ["queued", "running", "waiting", "held"].includes(s.status),
  ).length;

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName?.toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select") return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (visible.length === 0) return;
      if (e.key === "j") {
        e.preventDefault();
        setFocusedIdx((i) => Math.min(visible.length - 1, i + 1));
      } else if (e.key === "k") {
        e.preventDefault();
        setFocusedIdx((i) => Math.max(0, i <= 0 ? 0 : i - 1));
      } else if (e.key === "Enter" && focusedIdx >= 0 && focusedIdx < visible.length) {
        e.preventDefault();
        navigate(`/?decision=${encodeURIComponent(visible[focusedIdx].id)}`);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [visible, focusedIdx, navigate]);

  return (
    <div className="panel" style={{ flex: 1 }}>
      <div className="panel-header" style={{ flexWrap: "wrap" }}>
        <div className="panel-title">
          <Inbox size={15} /> Decision Inbox
          <span className={`badge ${openDecisions.length > 0 ? "waiting" : "done"}`}>
            {openDecisions.length} waiting
          </span>
        </div>

        <div className="row" style={{ gap: 8 }}>
          <button
            type="button"
            className={`btn sm ${showResolved ? "primary" : ""}`}
            onClick={() => setShowResolved((v) => !v)}
          >
            {showResolved
              ? `Showing All (${decisions.length})`
              : `Show Resolved (${resolvedDecisions.length})`}
          </button>
          <button
            type="button"
            className="btn stop sm"
            disabled={activeRunCount === 0}
            onClick={() => void stopAllRuns()}
          >
            <OctagonX size={12} /> Stop All Runs ({activeRunCount})
          </button>
        </div>
      </div>

      {/* Filter Ribbon */}
      <div
        className="between"
        style={{
          padding: "8px 14px",
          borderBottom: "1px solid var(--border-subtle)",
          background: "var(--bg-elevated)",
          flexWrap: "wrap",
          gap: 8,
        }}
      >
        <div className="row" style={{ flexWrap: "wrap", gap: 6 }}>
          {FILTERS.map((f) => {
            const count = openDecisions.filter((d) => f.id === "all" || d.kind === f.id).length;
            return (
              <button
                key={f.id}
                type="button"
                className={`btn sm ${kindFilter === f.id ? "primary" : ""}`}
                onClick={() => setKindFilter(f.id)}
              >
                {f.label} ({count})
              </button>
            );
          })}
        </div>
        <span className="muted" style={{ fontSize: 12 }}>
          Approvals bind strictly to PR head commit SHA · Keys: J/K navigate, Enter decide, Ctrl+K
          command palette
        </span>
      </div>

      <div className="panel-body">
        {error && (
          <div
            className="card"
            style={{
              marginBottom: 12,
              borderLeft: "3px solid var(--state-failed)",
              color: "var(--state-failed)",
              fontSize: 13,
            }}
          >
            {error}
          </div>
        )}

        {loading ? (
          <div className="card muted" style={{ padding: 24, textAlign: "center" }}>
            Loading decisions from local SQLite store…
          </div>
        ) : visible.length === 0 ? (
          <div className="card muted" style={{ padding: 28, textAlign: "center" }}>
            <div style={{ fontWeight: 600, color: "var(--text-primary)", marginBottom: 6 }}>
              No pending decisions
            </div>
            <div style={{ fontSize: 13 }}>
              Questions, solution selections, head-SHA merge approvals, and permission prompts from
              your running sessions appear here automatically via SSE. Click any GitHub work item in
              the left rail or press <strong>+ Run</strong> to start a flow.
            </div>
          </div>
        ) : (
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fill, minmax(340px, 1fr))",
              gap: 12,
            }}
          >
            {visible.map((item, idx) => (
              <DecisionCard
                key={`${item.source}-${item.id}`}
                item={item}
                highlighted={idx === focusedIdx}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
