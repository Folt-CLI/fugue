import { BarChart3 } from "lucide-react";
import { useOrchestrator } from "../state/OrchestratorContext";

export function UsageView() {
  const { runs } = useOrchestrator();

  const rows = runs.flatMap((run) =>
    run.stages
      .filter((s) => s.durationSec > 0 || (s.tokensIn ?? 0) > 0)
      .map((s) => ({
        key: `${run.id}-${s.id}`,
        repo: run.repo,
        ticketNumber: run.ticketNumber,
        stage: s.label,
        role: s.role ?? "engine",
        status: s.status,
        durationSec: s.durationSec,
        tokensIn: s.tokensIn ?? 0,
        tokensOut: s.tokensOut ?? 0,
      })),
  );

  const totalTokensIn = rows.reduce((acc, r) => acc + r.tokensIn, 0);
  const totalTokensOut = rows.reduce((acc, r) => acc + r.tokensOut, 0);
  const totalSec = rows.reduce((acc, r) => acc + r.durationSec, 0);

  return (
    <div className="panel" style={{ flex: 1 }}>
      <div className="panel-header" style={{ flexWrap: "wrap" }}>
        <div className="panel-title">
          <BarChart3 size={15} /> Usage — Per-Stage Time & Tokens
        </div>
        <span className="muted" style={{ fontSize: 12 }}>
          Subscription mode · elapsed time and token counts only (no invented dollar costs)
        </span>
      </div>

      <div
        className="row"
        style={{
          padding: "10px 14px",
          borderBottom: "1px solid var(--border-subtle)",
          background: "var(--bg-elevated)",
          gap: 16,
          flexWrap: "wrap",
        }}
      >
        <div className="card" style={{ minWidth: 170 }}>
          <div className="muted" style={{ fontSize: 12, fontWeight: 500 }}>
            Total elapsed time
          </div>
          <div className="mono" style={{ fontSize: 22, fontWeight: 700, color: "var(--state-running)" }}>
            {Math.floor(totalSec / 60)}m {totalSec % 60}s
          </div>
        </div>
        <div className="card" style={{ minWidth: 170 }}>
          <div className="muted" style={{ fontSize: 12, fontWeight: 500 }}>
            Input tokens
          </div>
          <div className="mono" style={{ fontSize: 22, fontWeight: 700 }}>
            {totalTokensIn.toLocaleString()}
          </div>
        </div>
        <div className="card" style={{ minWidth: 170 }}>
          <div className="muted" style={{ fontSize: 12, fontWeight: 500 }}>
            Output tokens
          </div>
          <div className="mono" style={{ fontSize: 22, fontWeight: 700 }}>
            {totalTokensOut.toLocaleString()}
          </div>
        </div>
      </div>

      <div className="panel-body">
        <table className="data-table">
          <thead>
            <tr>
              <th>Work Item</th>
              <th>Stage</th>
              <th>Role</th>
              <th>Status</th>
              <th>Elapsed</th>
              <th>Tokens In</th>
              <th>Tokens Out</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.key}>
                <td className="mono" style={{ color: "var(--state-running)" }}>
                  {r.repo.split("/")[1]}#{r.ticketNumber}
                </td>
                <td style={{ fontWeight: 500 }}>{r.stage}</td>
                <td className="mono secondary">{r.role}</td>
                <td>
                  <span className={`badge ${r.status === "pending" ? "idle" : r.status}`}>
                    {r.status}
                  </span>
                </td>
                <td className="mono">{r.durationSec}s</td>
                <td className="mono">{r.tokensIn > 0 ? r.tokensIn.toLocaleString() : "—"}</td>
                <td className="mono">{r.tokensOut > 0 ? r.tokensOut.toLocaleString() : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
