import { BarChart3 } from "lucide-react";
import { useOrchestrator } from "../state/OrchestratorContext";

export function UsageView() {
  const { telemetry } = useOrchestrator();
  const rows = telemetry?.usage_rows ?? [];
  const totalSec = telemetry?.totals.elapsed_sec ?? 0;
  const totalTokensIn = telemetry?.totals.tokens_in ?? 0;
  const totalTokensOut = telemetry?.totals.tokens_out ?? 0;

  return (
    <div className="panel" style={{ flex: 1 }}>
      <div className="panel-header" style={{ flexWrap: "wrap" }}>
        <div className="panel-title">
          <BarChart3 size={15} /> Usage — Per-Stage Time & Tokens
        </div>
        <span className="muted" style={{ fontSize: 12 }}>
          Subscription mode · recorded elapsed time and token counts only (no invented dollar costs)
        </span>
      </div>

      <div
        className="row"
        style={{
          padding: "12px 16px",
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
            {totalTokensIn > 0 ? totalTokensIn.toLocaleString() : "—"}
          </div>
        </div>
        <div className="card" style={{ minWidth: 170 }}>
          <div className="muted" style={{ fontSize: 12, fontWeight: 500 }}>
            Output tokens
          </div>
          <div className="mono" style={{ fontSize: 22, fontWeight: 700 }}>
            {totalTokensOut > 0 ? totalTokensOut.toLocaleString() : "—"}
          </div>
        </div>
      </div>

      <div className="panel-body">
        {rows.length === 0 ? (
          <div className="card muted" style={{ padding: 24, textAlign: "center", fontSize: 13 }}>
            No stage usage recorded yet. Elapsed time and token counts populate automatically as
            sessions run.
          </div>
        ) : (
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
                    {r.repo.split("/")[1] || r.repo}#{r.ticket_number}
                  </td>
                  <td style={{ fontWeight: 500 }}>{r.stage}</td>
                  <td className="mono secondary">{r.role}</td>
                  <td>
                    <span className={`badge ${r.status === "pending" ? "idle" : r.status}`}>
                      {r.status}
                    </span>
                  </td>
                  <td className="mono">{r.duration_sec}s</td>
                  <td className="mono">
                    {r.tokens_in !== null && r.tokens_in > 0 ? r.tokens_in.toLocaleString() : "—"}
                  </td>
                  <td className="mono">
                    {r.tokens_out !== null && r.tokens_out > 0
                      ? r.tokens_out.toLocaleString()
                      : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
