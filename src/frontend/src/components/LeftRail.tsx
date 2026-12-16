import { useMemo, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { Link, useNavigate, useParams } from "react-router-dom";
import { FolderGit2, Plus, Search, X } from "lucide-react";
import type { TicketSize } from "../data/mockOrchestrator";
import { useOrchestrator } from "../state/OrchestratorContext";

export function LeftRail() {
  const { runs, launchMockRun } = useOrchestrator();
  const { runId } = useParams();
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [dialogOpen, setDialogOpen] = useState(false);
  const [newRepo, setNewRepo] = useState("Folt-CLI/fugue");
  const [newNumber, setNewNumber] = useState("430");
  const [newTitle, setNewTitle] = useState("Add origin middleware for local SSE stream");
  const [newSize, setNewSize] = useState<TicketSize>("S");

  const grouped = useMemo(() => {
    const q = query.trim().toLowerCase();
    const filtered = q
      ? runs.filter(
          (r) =>
            r.repo.toLowerCase().includes(q) ||
            r.ticketTitle.toLowerCase().includes(q) ||
            String(r.ticketNumber).includes(q),
        )
      : runs;
    const map = new Map<string, typeof runs>();
    for (const run of filtered) {
      const list = map.get(run.repo) ?? [];
      list.push(run);
      map.set(run.repo, list);
    }
    return Array.from(map.entries());
  }, [runs, query]);

  const handleLaunch = () => {
    const num = Number.parseInt(newNumber, 10);
    if (!Number.isFinite(num) || num <= 0) return;
    const created = launchMockRun(newRepo, num, newTitle, newSize);
    setDialogOpen(false);
    navigate(`/runs/${created.id}`);
  };

  return (
    <aside className="orch-rail left" aria-label="Repositories and work items">
      <div className="orch-rail-header">
        <div className="orch-rail-title">
          <FolderGit2 size={13} /> Repos & Work Items
        </div>

        <Dialog.Root open={dialogOpen} onOpenChange={setDialogOpen}>
          <Dialog.Trigger asChild>
            <button type="button" className="btn primary sm" title="Simulate a new mock run">
              <Plus size={11} /> Sim Run
            </button>
          </Dialog.Trigger>
          <Dialog.Portal>
            <Dialog.Overlay className="rx-dialog-overlay" />
            <Dialog.Content className="rx-dialog-content">
              <div className="panel-header">
                <Dialog.Title className="panel-title">Launch Simulated Run (Phase 1 Mock)</Dialog.Title>
                <Dialog.Close asChild>
                  <button type="button" className="btn ghost sm" aria-label="Close">
                    <X size={13} />
                  </button>
                </Dialog.Close>
              </div>
              <div className="panel-body col" style={{ gap: 10 }}>
                <Dialog.Description className="secondary" style={{ margin: 0, fontSize: 12 }}>
                  Starts an in-memory mock run without touching GitHub or spawning real agents.
                </Dialog.Description>
                <label className="col" style={{ gap: 4 }}>
                  <span className="mono muted" style={{ fontSize: 10.5 }}>
                    REPOSITORY
                  </span>
                  <input
                    className="field-input mono"
                    value={newRepo}
                    onChange={(e) => setNewRepo(e.target.value)}
                  />
                </label>
                <div className="row" style={{ gap: 10 }}>
                  <label className="col" style={{ gap: 4, flex: 1 }}>
                    <span className="mono muted" style={{ fontSize: 10.5 }}>
                      TICKET #
                    </span>
                    <input
                      className="field-input mono"
                      value={newNumber}
                      onChange={(e) => setNewNumber(e.target.value)}
                    />
                  </label>
                  <label className="col" style={{ gap: 4, flex: 1 }}>
                    <span className="mono muted" style={{ fontSize: 10.5 }}>
                      SIZE
                    </span>
                    <select
                      className="field-input mono"
                      value={newSize}
                      onChange={(e) => setNewSize(e.target.value as TicketSize)}
                    >
                      <option value="XS">XS</option>
                      <option value="S">S</option>
                      <option value="M">M</option>
                      <option value="L">L (Question)</option>
                    </select>
                  </label>
                </div>
                <label className="col" style={{ gap: 4 }}>
                  <span className="mono muted" style={{ fontSize: 10.5 }}>
                    WORK ITEM TITLE
                  </span>
                  <input
                    className="field-input"
                    value={newTitle}
                    onChange={(e) => setNewTitle(e.target.value)}
                  />
                </label>
                <div className="between" style={{ paddingTop: 6 }}>
                  <Dialog.Close asChild>
                    <button type="button" className="btn ghost sm">
                      Cancel
                    </button>
                  </Dialog.Close>
                  <button type="button" className="btn primary" onClick={handleLaunch}>
                    Start Mock Run
                  </button>
                </div>
              </div>
            </Dialog.Content>
          </Dialog.Portal>
        </Dialog.Root>
      </div>

      <div style={{ padding: "8px 10px 0" }}>
        <div className="row" style={{ position: "relative" }}>
          <Search
            size={13}
            className="muted"
            style={{ position: "absolute", left: 9, pointerEvents: "none" }}
          />
          <input
            className="field-input mono"
            style={{ paddingLeft: 28, fontSize: 11.5 }}
            placeholder="Filter repo or #ticket…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
      </div>

      <div className="orch-rail-body">
        {grouped.map(([repo, repoRuns]) => (
          <div key={repo} className="repo-group">
            <div className="repo-group-head">
              <span className="truncate">{repo}</span>
              <span>{repoRuns.length}</span>
            </div>
            {repoRuns.map((run) => {
              const activeStage =
                run.stages.find((s) => s.status === "running") ??
                run.stages.find((s) => s.status === "waiting") ??
                run.stages.find((s) => s.status === "failed") ??
                run.stages[run.stages.length - 1];
              const isSelected = runId === run.id;
              return (
                <Link
                  key={run.id}
                  to={`/runs/${run.id}`}
                  className={`ticket-row ${run.overallStatus} ${isSelected ? "selected" : ""}`}
                >
                  <div className="between">
                    <span className="mono" style={{ fontSize: 12, fontWeight: 600, color: "var(--state-running)" }}>
                      #{run.ticketNumber} · {run.size}
                    </span>
                    <span className={`badge ${run.overallStatus === "stopped" ? "failed" : run.overallStatus}`}>
                      {run.overallStatus === "running" && <span className="state-dot pulse" />}
                      {activeStage.label}
                    </span>
                  </div>
                  <div className="truncate" style={{ fontWeight: 500, fontSize: 13 }}>
                    {run.ticketTitle}
                  </div>
                  <div className="between muted" style={{ fontSize: 11.5 }}>
                    <span>{run.ticketStatus}</span>
                    {run.pullRequest ? <span className="mono">PR #{run.pullRequest}</span> : <span>{run.issueType}</span>}
                  </div>
                </Link>
              );
            })}
          </div>
        ))}
      </div>
    </aside>
  );
}
