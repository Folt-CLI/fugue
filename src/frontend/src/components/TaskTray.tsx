import { useNavigate } from "react-router-dom";
import { Activity, Clock } from "lucide-react";
import { useOrchestrator } from "../state/OrchestratorContext";

function formatElapsed(totalSeconds: number): string {
  const safe = Math.max(0, totalSeconds);
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function TaskTray() {
  const { sessions, tickSec } = useOrchestrator();
  const navigate = useNavigate();

  const active = sessions.filter((s) =>
    ["queued", "running", "waiting", "held"].includes(s.status),
  );
  // Reference tickSec so elapsed counters refresh every second while runs are active.
  const nowMs = Date.now() + tickSec * 0;

  return (
    <footer className="task-tray" aria-label="Background task tray">
      <div className="task-tray-bar">
        <div className="task-tray-label">
          <Activity size={13} style={{ color: "var(--state-running)" }} />
          <span>Background Agents ({active.length})</span>
        </div>

        {active.length === 0 ? (
          <span className="muted" style={{ fontSize: 12 }}>
            No running agents — all background slots idle.
          </span>
        ) : (
          active.map((session) => {
            const startedMs = Date.parse(session.created_at);
            const elapsedSec = Number.isFinite(startedMs)
              ? Math.floor((nowMs - startedMs) / 1000)
              : 0;
            const tone =
              session.status === "waiting" || session.status === "held"
                ? "waiting"
                : "running";
            const roleLabel = session.active_agents[0] || session.kind;
            return (
              <button
                key={session.id}
                type="button"
                className={`task-chip ${tone}`}
                onClick={() => navigate(`/runs/${session.id}`)}
                title={`Jump to ${session.repo}#${session.ticket_number}`}
              >
                <span
                  className={`state-dot ${tone === "running" ? "pulse" : ""}`}
                  style={{
                    color:
                      tone === "waiting" ? "var(--state-waiting)" : "var(--state-running)",
                  }}
                />
                <span className="mono" style={{ color: "var(--state-running)", fontWeight: 600 }}>
                  #{session.ticket_number}
                </span>
                <span className="muted">{roleLabel}</span>
                <span>· {session.step || session.status}</span>
                <span className="row mono muted" style={{ gap: 3 }}>
                  <Clock size={11} />
                  {formatElapsed(elapsedSec)}
                </span>
              </button>
            );
          })
        )}
      </div>
    </footer>
  );
}
