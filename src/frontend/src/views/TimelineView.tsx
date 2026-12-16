import { useNavigate } from "react-router-dom";
import { Clock3, History } from "lucide-react";
import { useOrchestrator } from "../state/OrchestratorContext";

function formatSec(sec: number): string {
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}m ${String(s).padStart(2, "0")}s`;
}

export function TimelineView() {
  const { telemetry, historicalRuns } = useOrchestrator();
  const navigate = useNavigate();

  const lanes = telemetry?.timeline_lanes ?? [];
  const maxWindowSec = Math.max(60, ...lanes.map((l) => l.total_sec));

  const totalWaitSec = lanes.reduce(
    (sum, lane) =>
      sum +
      lane.spans
        .filter((sp) => sp.status === "waiting")
        .reduce((a, b) => a + b.duration_sec, 0),
    0,
  );
  const totalFailSpans = lanes.reduce(
    (sum, lane) => sum + lane.spans.filter((sp) => sp.status === "failed").length,
    0,
  );
  const totalActiveSec = lanes.reduce(
    (sum, lane) =>
      sum +
      lane.spans
        .filter((sp) => sp.status === "done" || sp.status === "running")
        .reduce((a, b) => a + b.duration_sec, 0),
    0,
  );

  return (
    <div className="panel" style={{ flex: 1 }}>
      <div className="panel-header" style={{ flexWrap: "wrap" }}>
        <div className="panel-title">
          <Clock3 size={15} /> Execution Timeline — Parallel Run Lanes
        </div>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          <span className="badge running">Active {formatSec(totalActiveSec)}</span>
          <span className="badge waiting">Waiting {formatSec(totalWaitSec)}</span>
          <span className="badge failed">{totalFailSpans} failed</span>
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
          <span>0s</span>
          <span>{formatSec(Math.round(maxWindowSec * 0.25))}</span>
          <span>{formatSec(Math.round(maxWindowSec * 0.5))}</span>
          <span>{formatSec(Math.round(maxWindowSec * 0.75))}</span>
          <span>{formatSec(maxWindowSec)}</span>
        </div>
        <span style={{ textAlign: "right" }}>State</span>
      </div>

      <div className="panel-body col" style={{ gap: 18 }}>
        {lanes.length === 0 ? (
          <div className="card muted" style={{ padding: 24, textAlign: "center", fontSize: 13 }}>
            No recorded session timeline spans yet. Start a run from the left rail to watch live
            stage lanes populate from SQLite events.
          </div>
        ) : (
          <div className="timeline-grid">
            {lanes.map((lane) => {
              const badgeTone =
                lane.status === "running" || lane.status === "queued"
                  ? "running"
                  : lane.status === "waiting" || lane.status === "held"
                    ? "waiting"
                    : lane.status === "finished"
                      ? "done"
                      : "failed";
              return (
                <div
                  key={lane.session_id}
                  className="timeline-lane"
                  style={{ cursor: "pointer" }}
                  onClick={() => navigate(`/runs/${lane.session_id}`)}
                >
                  <div className="col" style={{ gap: 2, minWidth: 0 }}>
                    <span
                      className="mono"
                      style={{ fontSize: 12, fontWeight: 600, color: "var(--state-running)" }}
                    >
                      {lane.repo.split("/")[1] || lane.repo}#{lane.ticket_number} · {lane.kind}
                    </span>
                    <span className="truncate" style={{ fontWeight: 500, fontSize: 13 }}>
                      {lane.ticket_title || `${lane.repo}#${lane.ticket_number}`}
                    </span>
                  </div>

                  <div className="timeline-track">
                    {lane.spans.map((span) => {
                      const leftPct = Math.min(96, (span.start_sec / maxWindowSec) * 100);
                      const widthPct = Math.max(
                        4,
                        Math.min(100 - leftPct, (span.duration_sec / maxWindowSec) * 100),
                      );
                      return (
                        <div
                          key={span.id}
                          className={`timeline-span ${span.status}`}
                          style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                          title={`${span.label} (${formatSec(span.duration_sec)})${
                            span.note ? ` — ${span.note}` : ""
                          }`}
                        >
                          {span.label}
                        </div>
                      );
                    })}
                  </div>

                  <div style={{ textAlign: "right" }}>
                    <span className={`badge ${badgeTone}`}>{lane.status}</span>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {/* Historical .fugue/runs/*.jsonl discovered in local workspaces */}
        {historicalRuns.length > 0 && (
          <div className="col" style={{ gap: 8 }}>
            <div className="row muted" style={{ fontSize: 12.5, fontWeight: 600 }}>
              <History size={13} /> Local CLI Run History (.fugue/runs/*.jsonl)
            </div>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Repository</th>
                  <th>Subject</th>
                  <th>Flow</th>
                  <th>State</th>
                  <th>Events</th>
                </tr>
              </thead>
              <tbody>
                {historicalRuns.slice(0, 20).map((run) => (
                  <tr key={run.file_path}>
                    <td className="mono">{run.repo}</td>
                    <td>{run.subject}</td>
                    <td className="mono secondary">{run.flow}</td>
                    <td>
                      <span
                        className={`badge ${
                          run.state === "finished"
                            ? "done"
                            : run.state === "running"
                              ? "running"
                              : "idle"
                        }`}
                      >
                        {run.state}
                      </span>
                    </td>
                    <td className="mono">{run.event_count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
