import { Link } from "react-router-dom";
import { BellRing, OctagonX } from "lucide-react";
import { useOrchestrator } from "../state/OrchestratorContext";
import { DecisionCard } from "./DecisionCard";

export function RightDecisionRail() {
  const { decisions, sessions, stopAllRuns } = useOrchestrator();
  const pending = decisions.filter((d) => !d.resolved);
  const activeRunCount = sessions.filter((s) =>
    ["queued", "running", "waiting", "held"].includes(s.status),
  ).length;

  return (
    <aside className="orch-rail right" aria-label="Decision inbox">
      <div className="orch-rail-header">
        <div className="orch-rail-title">
          <BellRing size={14} /> Decision Inbox
        </div>
        <div className="row" style={{ gap: 6 }}>
          <span className={`badge ${pending.length > 0 ? "waiting" : "done"}`}>
            {pending.length} open
          </span>
          <Link to="/" className="btn ghost sm" style={{ textDecoration: "none" }}>
            Expand
          </Link>
        </div>
      </div>

      {/* Always-visible stop control */}
      <div
        className="between"
        style={{
          padding: "8px 12px",
          borderBottom: "1px solid var(--border-subtle)",
          background: "var(--bg-elevated)",
        }}
      >
        <span className="secondary" style={{ fontSize: 12 }}>
          {activeRunCount} active run{activeRunCount === 1 ? "" : "s"}
        </span>
        <button
          type="button"
          className="btn stop sm"
          disabled={activeRunCount === 0}
          onClick={() => void stopAllRuns()}
        >
          <OctagonX size={12} /> Stop All Runs
        </button>
      </div>

      <div className="orch-rail-body">
        {pending.length === 0 ? (
          <div className="card muted" style={{ fontSize: 12.5 }}>
            Decision inbox clear — no Questions, solution selections, merge approvals, or permission
            prompts waiting.
          </div>
        ) : (
          pending.map((item) => <DecisionCard key={`${item.source}-${item.id}`} item={item} compact />)
        )}
      </div>
    </aside>
  );
}
