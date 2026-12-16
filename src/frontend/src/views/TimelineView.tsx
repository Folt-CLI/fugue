import { useNavigate } from "react-router-dom";
import { Clock3 } from "lucide-react";
import { useOrchestrator } from "../state/OrchestratorContext";

const TOTAL_WINDOW_MIN = 12;

export function TimelineView() {
  const { runs } = useOrchestrator();
  const navigate = useNavigate();

  const totalWaitMin = runs.reduce(
    (sum, r) =>
      sum + r.timeline.filter((t) => t.status === "waiting").reduce((a, b) => a + b.durationMin, 0),
    0,
  );
  const totalFailSpans = runs.reduce(
    (sum, r) => sum + r.timeline.filter((t) => t.status === "failed").length,
    0,
  );
  const totalActiveMin = runs.reduce(
    (sum, r) =>
      sum +
      r.timeline
        .filter((t) => t.status === "done" || t.status === "running")
        .reduce((a, b) => a + b.durationMin, 0),
    0,
  );

  return (
    <div className="panel" style={{ flex: 1 }}>
      <div className="panel-header" style={{ flexWrap: "wrap" }}>
        <div className="panel-title">
          <Clock3 size={14} /> Execution Timeline — Parallel Run Lanes
        </div>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          <span className="badge running">Active {totalActiveMin.toFixed(1)}m</span>
          <span className="badge waiting">Waiting on Developer {totalWaitMin.toFixed(1)}m</span>
          <span className="badge failed">{totalFailSpans} Failure / Repair</span>
        </div>
      </div>

      {/* Time Axis Header */}
      <div
        className="mono muted"
        style={{
          display: "grid",
          gridTemplateColumns: "205px minmax(0, 1fr) 86px",
          gap: 14,
          padding: "9px 28px",
          borderBottom: "1px solid var(--border-subtle)",
          fontSize: 11.5,
          fontWeight: 600,
          background: "var(--bg-elevated)",
        }}
      >
        <span>Work item</span>
        <div className="between">
          <span>0m</span>
          <span>3m</span>
          <span>6m</span>
          <span>9m</span>
          <span>12m (now)</span>
        </div>
        <span style={{ textAlign: "right" }}>State</span>
      </div>

      <div className="panel-body">
        <div className="timeline-grid">
          {runs.map((run) => (
            <div
              key={run.id}
              className="timeline-lane"
              style={{ cursor: "pointer" }}
              onClick={() => navigate(`/runs/${run.id}`)}
            >
              <div className="col" style={{ gap: 2, minWidth: 0 }}>
                <span className="mono" style={{ fontSize: 12, fontWeight: 600, color: "var(--state-running)" }}>
                  {run.repo.split("/")[1]}#{run.ticketNumber} · {run.size}
                </span>
                <span className="truncate" style={{ fontWeight: 500, fontSize: 13 }}>
                  {run.ticketTitle}
                </span>
              </div>

              <div className="timeline-track">
                {run.timeline.map((span) => {
                  const leftPct = Math.min(96, (span.startMin / TOTAL_WINDOW_MIN) * 100);
                  const widthPct = Math.max(
                    4,
                    Math.min(100 - leftPct, (span.durationMin / TOTAL_WINDOW_MIN) * 100),
                  );
                  return (
                    <div
                      key={span.id}
                      className={`timeline-span ${span.status}`}
                      style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                      title={`${span.label} (${span.durationMin.toFixed(1)}m)${span.note ? ` — ${span.note}` : ""}`}
                    >
                      {span.label}
                    </div>
                  );
                })}
              </div>

              <div style={{ textAlign: "right" }}>
                <span className={`badge ${run.overallStatus === "stopped" ? "failed" : run.overallStatus}`}>
                  {run.overallStatus}
                </span>
              </div>
            </div>
          ))}
        </div>

        {/* Legend */}
        <div className="row mono muted" style={{ marginTop: 16, gap: 14, fontSize: 11, flexWrap: "wrap" }}>
          <span className="row" style={{ gap: 5 }}>
            <span className="state-dot" style={{ color: "var(--state-done)" }} /> Completed stage
          </span>
          <span className="row" style={{ gap: 5 }}>
            <span className="state-dot pulse" style={{ color: "var(--state-running)" }} /> Running agent
          </span>
          <span className="row" style={{ gap: 5 }}>
            <span className="state-dot" style={{ color: "var(--state-waiting)" }} /> Waiting on developer decision
          </span>
          <span className="row" style={{ gap: 5 }}>
            <span className="state-dot" style={{ color: "var(--state-failed)" }} /> Review finding / failure
          </span>
        </div>
      </div>
    </div>
  );
}
