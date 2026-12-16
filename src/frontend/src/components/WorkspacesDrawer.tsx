import { useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { FolderGit2, GitBranch, HardDrive, Plus, RefreshCw, Trash2, X } from "lucide-react";
import { api } from "../api/client";
import { useOrchestrator } from "../state/OrchestratorContext";

export function WorkspacesDrawer() {
  const { workspaces, refreshAll, scanWorkspaces } = useOrchestrator();
  const [open, setOpen] = useState(false);
  const [newPath, setNewPath] = useState("");
  const [busy, setBusy] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const handleRegister = async () => {
    if (!newPath.trim()) return;
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const ws = await api.registerWorkspace(newPath.trim());
      setNewPath("");
      setStatusMsg(`Registered ${ws.slug} (${ws.path}).`);
      await refreshAll();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to register workspace.");
    } finally {
      setBusy(false);
    }
  };

  const handleScan = async () => {
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await scanWorkspaces();
      setStatusMsg("Workspace scan complete.");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Scan failed.");
    } finally {
      setBusy(false);
    }
  };

  const handlePrune = async (slug: string) => {
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await api.pruneWorktrees(slug, true);
      const skippedCount = res.skipped.length;
      setStatusMsg(
        `${slug}: pruned refs, removed ${res.removed.length} clean merged worktree${
          res.removed.length === 1 ? "" : "s"
        }${skippedCount > 0 ? `, skipped ${skippedCount} active/dirty` : ""}.`,
      );
      await refreshAll();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Prune failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleRemoveWorkspace = async (slug: string) => {
    setBusy(true);
    setErrorMsg(null);
    try {
      await api.deleteWorkspace(slug);
      setStatusMsg(`Unregistered ${slug} (local files untouched).`);
      await refreshAll();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to remove workspace.");
    } finally {
      setBusy(false);
    }
  };

  const totalWorktrees = workspaces.reduce(
    (sum, ws) => sum + Math.max(0, (ws.worktrees?.length ?? 1) - 1),
    0,
  );

  return (
    <Dialog.Root open={open} onOpenChange={setOpen}>
      <Dialog.Trigger asChild>
        <button
          type="button"
          className="btn ghost sm"
          title="Manage local repositories and Git worktrees"
        >
          <HardDrive size={13} />
          Workspaces ({workspaces.length})
        </button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="rx-dialog-overlay" />
        <Dialog.Content className="rx-dialog-content" style={{ width: "min(680px, calc(100vw - 32px))" }}>
          <div className="panel-header">
            <Dialog.Title className="panel-title">
              <FolderGit2 size={15} /> Workspaces & Worktree Hygiene
              <span className="badge idle">{totalWorktrees} secondary worktrees</span>
            </Dialog.Title>
            <div className="row" style={{ gap: 6 }}>
              <button
                type="button"
                className="btn sm"
                disabled={busy}
                onClick={() => void handleScan()}
              >
                <RefreshCw size={12} /> Scan Local Roots
              </button>
              <Dialog.Close asChild>
                <button type="button" className="btn ghost sm" aria-label="Close">
                  <X size={15} />
                </button>
              </Dialog.Close>
            </div>
          </div>

          <div className="panel-body col" style={{ gap: 14 }}>
            <Dialog.Description className="secondary" style={{ margin: 0, fontSize: 13 }}>
              Register local Git checkouts for Fugue flows and safely prune stale or clean merged
              worktrees. Dirty worktrees and unmerged branches are never deleted.
            </Dialog.Description>

            <div className="row" style={{ gap: 8 }}>
              <input
                className="field-input mono"
                placeholder="/home/admin/Coding/my-repo"
                value={newPath}
                onChange={(e) => setNewPath(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && newPath.trim()) void handleRegister();
                }}
              />
              <button
                type="button"
                className="btn primary sm"
                disabled={busy || !newPath.trim()}
                onClick={() => void handleRegister()}
              >
                <Plus size={12} /> Register
              </button>
            </div>

            {statusMsg && (
              <div
                className="card"
                style={{
                  borderLeft: "3px solid var(--state-done)",
                  color: "var(--state-done)",
                  fontSize: 12.5,
                }}
              >
                {statusMsg}
              </div>
            )}

            {errorMsg && (
              <div
                className="card"
                style={{
                  borderLeft: "3px solid var(--state-failed)",
                  color: "var(--state-failed)",
                  fontSize: 12.5,
                }}
              >
                {errorMsg}
              </div>
            )}

            {workspaces.length === 0 ? (
              <div className="card muted" style={{ fontSize: 13, textAlign: "center", padding: 20 }}>
                No local workspaces registered yet. Click <strong>Scan Local Roots</strong> or enter
                a repository path above.
              </div>
            ) : (
              <div className="col" style={{ gap: 10 }}>
                {workspaces.map((ws) => {
                  const secondary = (ws.worktrees ?? []).filter((w) => w.is_main !== "true");
                  return (
                    <div key={ws.id} className="card col" style={{ gap: 8 }}>
                      <div className="between" style={{ flexWrap: "wrap" }}>
                        <div className="col" style={{ gap: 2, minWidth: 0 }}>
                          <div className="row" style={{ gap: 8 }}>
                            <span
                              className="mono"
                              style={{ fontWeight: 600, color: "var(--state-running)" }}
                            >
                              {ws.slug}
                            </span>
                            {ws.current_branch && (
                              <span className="sha-pill">
                                <GitBranch size={11} /> {ws.current_branch}
                              </span>
                            )}
                          </div>
                          <span className="mono muted truncate" style={{ fontSize: 11.5 }}>
                            {ws.path}
                          </span>
                        </div>
                        <div className="row" style={{ gap: 6 }}>
                          <button
                            type="button"
                            className="btn sm"
                            disabled={busy}
                            onClick={() => void handlePrune(ws.slug)}
                            title="Prune stale git worktree refs and remove clean merged worktrees"
                          >
                            Prune Merged ({secondary.length})
                          </button>
                          <button
                            type="button"
                            className="btn ghost sm"
                            disabled={busy}
                            onClick={() => void handleRemoveWorkspace(ws.slug)}
                            title="Unregister workspace"
                          >
                            <Trash2 size={13} />
                          </button>
                        </div>
                      </div>

                      {secondary.length > 0 && (
                        <div className="col" style={{ gap: 4, paddingTop: 4 }}>
                          {secondary.map((wt) => (
                            <div
                              key={wt.path}
                              className="between mono"
                              style={{
                                fontSize: 11.5,
                                padding: "5px 8px",
                                borderRadius: "var(--radius-xs)",
                                background: "var(--bg-code)",
                              }}
                            >
                              <span className="truncate">{wt.branch || wt.name}</span>
                              <span
                                className={`badge ${wt.dirty === "true" ? "waiting" : "done"}`}
                              >
                                {wt.dirty === "true" ? "dirty" : "clean"}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
