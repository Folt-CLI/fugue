import { useNavigate } from "react-router-dom";
import { Activity, Clock } from "lucide-react";
import { useOrchestrator } from "../state/OrchestratorContext";

function formatElapsed(totalSeconds: number): string {
  const mins = Math.floor(totalSeconds / 60);
  const secs = totalSeconds % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function TaskTray() {
  const { tasks, tickSec } = useOrchestrator();
  const navigate = useNavigate();

  return (
    <footer className="task-tray" aria-label="Background task tray">
      <div className="task-tray-bar">
        <div className="task-tray-label">
          <Activity size={13} style={{ color: "var(--state-running)" }} />
          <span>Background Agents ({tasks.length})</span>
        </div>

        {tasks.length === 0 ? (
          <span className="mono muted" style={{ fontSize: 11 }}>
            No running agents — all background slots idle.
          </span>
        ) : (
          tasks.map((task) => {
            const elapsed =
              task.status === "running" ? task.startedOffsetSec + tickSec : task.startedOffsetSec;
            return (
              <button
                key={task.id}
                type="button"
                className={`task-chip ${task.status}`}
                onClick={() => navigate(`/runs/${task.runId}`)}
                title={`Jump to ${task.repo}#${task.ticketNumber} (${task.role})`}
              >
                <span
                  className={`state-dot ${task.status === "running" ? "pulse" : ""}`}
                  style={{
                    color:
                      task.status === "waiting"
                        ? "var(--state-waiting)"
                        : task.status === "failed"
                          ? "var(--state-failed)"
                          : "var(--state-running)",
                  }}
                />
                <span style={{ color: "var(--state-running)", fontWeight: 600 }}>
                  #{task.ticketNumber}
                </span>
                <span className="muted">{task.role}</span>
                <span>· {task.stage}:</span>
                <span className="secondary truncate" style={{ maxWidth: 210 }}>
                  {task.currentStep}
                </span>
                <span className="row muted" style={{ gap: 3 }}>
                  <Clock size={11} />
                  {formatElapsed(elapsed)}
                </span>
              </button>
            );
          })
        )}
      </div>
    </footer>
  );
}
