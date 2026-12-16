import { useMemo, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import * as Switch from "@radix-ui/react-switch";
import { Link, useNavigate, useParams } from "react-router-dom";
import { FolderGit2, Play, Plus, RefreshCw, Search, X } from "lucide-react";
import type { GithubTicketSummary, SessionKind, SessionStatus } from "../types/orchestrator";
import { useOrchestrator } from "../state/OrchestratorContext";

function defaultKindForTicket(ticket: GithubTicketSummary): SessionKind {
  const tier = ticket.tier.toLowerCase();
  const type = ticket.issue_type.toLowerCase();
  if (tier === "question" || type === "question") return "question";
  if (tier === "unit" || ["task", "test", "documentation"].includes(type)) return "unit";
  return "logic";
}

function rowTone(status: SessionStatus): string {
  if (status === "running" || status === "queued") return "running";
  if (status === "waiting" || status === "held") return "waiting";
  if (status === "finished") return "done";
  return "failed";
}

export function LeftRail() {
  const {
    sessions,
    workspaces,
    tickets,
    githubError,
    loading,
    launchSession,
    scanWorkspaces,
  } = useOrchestrator();
  const { runId } = useParams();
  const navigate = useNavigate();

  const [query, setQuery] = useState("");
  const [dialogOpen, setDialogOpen] = useState(false);
  const [launchError, setLaunchError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const [repo, setRepo] = useState("Folt-CLI/fugue");
  const [ticketNum, setTicketNum] = useState("");
  const [ticketTitle, setTicketTitle] = useState("");
  const [issueType, setIssueType] = useState("");
  const [kind, setKind] = useState<SessionKind>("logic");
  const [autoMode, setAutoMode] = useState(false);
  const [simulation, setSimulation] = useState(false);

  const openLaunchForTicket = (t: GithubTicketSummary) => {
    setRepo(t.repo);
    setTicketNum(String(t.number));
    setTicketTitle(t.title);
    setIssueType(t.issue_type);
    setKind(defaultKindForTicket(t));
    setLaunchError(null);
    setDialogOpen(true);
  };

  const openBlankLaunch = () => {
    setRepo(workspaces[0]?.slug ?? "Folt-CLI/fugue");
    setTicketNum("");
    setTicketTitle("");
    setIssueType("");
    setKind("logic");
    setLaunchError(null);
    setDialogOpen(true);
  };

  const handleLaunch = async () => {
    const num = Number.parseInt(ticketNum, 10);
    if (!repo.trim() || !Number.isFinite(num) || num <= 0) {
      setLaunchError("Enter a repository (owner/repo) and a positive ticket number.");
      return;
    }
    setLaunchError(null);
    setSubmitting(true);
    try {
      const created = await launchSession({
        kind,
        repo: repo.trim(),
        ticket_number: num,
        ticket_title: ticketTitle.trim(),
        issue_type: issueType.trim(),
        auto: autoMode,
        simulation,
      });
      setDialogOpen(false);
      navigate(`/runs/${created.id}`);
    } catch (err) {
      setLaunchError(err instanceof Error ? err.message : "Failed to launch session.");
    } finally {
      setSubmitting(false);
    }
  };

  const q = query.trim().toLowerCase();

  const groupedSessions = useMemo(() => {
    const filtered = q
      ? sessions.filter(
          (s) =>
            s.repo.toLowerCase().includes(q) ||
            s.ticket_title.toLowerCase().includes(q) ||
            String(s.ticket_number).includes(q),
        )
      : sessions;
    const map = new Map<string, typeof sessions>();
    for (const s of filtered) {
      const list = map.get(s.repo) ?? [];
      list.push(s);
      map.set(s.repo, list);
    }
    return Array.from(map.entries());
  }, [sessions, q]);

  const groupedTickets = useMemo(() => {
    const filtered = q
      ? tickets.filter(
          (t) =>
            t.repo.toLowerCase().includes(q) ||
            t.title.toLowerCase().includes(q) ||
            String(t.number).includes(q),
        )
      : tickets;
    const map = new Map<string, GithubTicketSummary[]>();
    for (const t of filtered) {
      const list = map.get(t.repo) ?? [];
      list.push(t);
      map.set(t.repo, list);
    }
    return Array.from(map.entries());
  }, [tickets, q]);

  return (
    <aside className="orch-rail left" aria-label="Repositories and work items">
      <div className="orch-rail-header">
        <div className="orch-rail-title">
          <FolderGit2 size={14} /> Repos & Work Items
        </div>

        <Dialog.Root open={dialogOpen} onOpenChange={setDialogOpen}>
          <Dialog.Trigger asChild>
            <button
              type="button"
              className="btn primary sm"
              onClick={openBlankLaunch}
              title="Start a Fugue workflow session"
            >
              <Plus size={12} /> Run
            </button>
          </Dialog.Trigger>
          <Dialog.Portal>
            <Dialog.Overlay className="rx-dialog-overlay" />
            <Dialog.Content className="rx-dialog-content">
              <div className="panel-header">
                <Dialog.Title className="panel-title">Start Fugue Run</Dialog.Title>
                <Dialog.Close asChild>
                  <button type="button" className="btn ghost sm" aria-label="Close">
                    <X size={14} />
                  </button>
                </Dialog.Close>
              </div>
              <div className="panel-body col" style={{ gap: 12 }}>
                <Dialog.Description className="secondary" style={{ margin: 0, fontSize: 13 }}>
                  Launches a real backend session via <code>POST /api/sessions</code>. Enable
                  simulation only if you want a dry run without invoking agents or GitHub.
                </Dialog.Description>

                {launchError && (
                  <div
                    className="card"
                    style={{
                      borderLeft: "3px solid var(--state-failed)",
                      color: "var(--state-failed)",
                      fontSize: 12.5,
                    }}
                  >
                    {launchError}
                  </div>
                )}

                <label className="col" style={{ gap: 4 }}>
                  <span className="muted" style={{ fontSize: 12, fontWeight: 500 }}>
                    Repository (owner/repo)
                  </span>
                  <input
                    className="field-input mono"
                    list="workspace-slugs"
                    value={repo}
                    onChange={(e) => setRepo(e.target.value)}
                    placeholder="Folt-CLI/fugue"
                  />
                  <datalist id="workspace-slugs">
                    {workspaces.map((ws) => (
                      <option key={ws.id} value={ws.slug} />
                    ))}
                  </datalist>
                </label>

                <div className="row" style={{ gap: 10 }}>
                  <label className="col" style={{ gap: 4, flex: 1 }}>
                    <span className="muted" style={{ fontSize: 12, fontWeight: 500 }}>
                      Ticket #
                    </span>
                    <input
                      className="field-input mono"
                      value={ticketNum}
                      onChange={(e) => setTicketNum(e.target.value)}
                      placeholder="425"
                    />
                  </label>
                  <label className="col" style={{ gap: 4, flex: 1 }}>
                    <span className="muted" style={{ fontSize: 12, fontWeight: 500 }}>
                      Workflow
                    </span>
                    <select
                      className="field-input"
                      value={kind}
                      onChange={(e) => setKind(e.target.value as SessionKind)}
                    >
                      <option value="logic">Analyse M (LogicFlow)</option>
                      <option value="unit">Work S/XS (UnitFlow)</option>
                      <option value="run">Full M Batch (RunFlow)</option>
                      <option value="question">Question Interview (QuestionFlow)</option>
                      <option value="delivery">Deliver PR (DeliveryFlow)</option>
                    </select>
                  </label>
                </div>

                <label className="col" style={{ gap: 4 }}>
                  <span className="muted" style={{ fontSize: 12, fontWeight: 500 }}>
                    Work item title (optional)
                  </span>
                  <input
                    className="field-input"
                    value={ticketTitle}
                    onChange={(e) => setTicketTitle(e.target.value)}
                    placeholder="Loaded automatically from GitHub if blank"
                  />
                </label>

                <div className="between" style={{ paddingTop: 2 }}>
                  <span className="secondary" style={{ fontSize: 13 }}>
                    Auto-approve non-blocking checkpoints
                  </span>
                  <Switch.Root
                    className="rx-switch"
                    checked={autoMode}
                    onCheckedChange={setAutoMode}
                  >
                    <Switch.Thumb className="rx-switch-thumb" />
                  </Switch.Root>
                </div>

                <div className="between">
                  <span className="secondary" style={{ fontSize: 13 }}>
                    Dry-run simulation mode (no agents / GitHub writes)
                  </span>
                  <Switch.Root
                    className="rx-switch"
                    checked={simulation}
                    onCheckedChange={setSimulation}
                  >
                    <Switch.Thumb className="rx-switch-thumb" />
                  </Switch.Root>
                </div>

                <div className="between" style={{ paddingTop: 6 }}>
                  <Dialog.Close asChild>
                    <button type="button" className="btn ghost sm">
                      Cancel
                    </button>
                  </Dialog.Close>
                  <button
                    type="button"
                    className="btn primary"
                    disabled={submitting}
                    onClick={() => void handleLaunch()}
                  >
                    <Play size={13} />
                    {submitting ? "Starting…" : "Start Run"}
                  </button>
                </div>
              </div>
            </Dialog.Content>
          </Dialog.Portal>
        </Dialog.Root>
      </div>

      <div style={{ padding: "10px 12px 0" }}>
        <div className="row" style={{ position: "relative" }}>
          <Search
            size={13}
            className="muted"
            style={{ position: "absolute", left: 10, pointerEvents: "none" }}
          />
          <input
            className="field-input"
            style={{ paddingLeft: 30, fontSize: 12.5 }}
            placeholder="Filter repo or #ticket…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
      </div>

      <div className="orch-rail-body">
        {/* Live Sessions */}
        <div className="repo-group">
          <div className="repo-group-head">
            <span>Sessions ({sessions.length})</span>
            <button
              type="button"
              className="btn ghost sm"
              style={{ padding: "2px 5px", fontSize: 11 }}
              onClick={() => void scanWorkspaces()}
              title="Scan local workspaces"
            >
              <RefreshCw size={11} /> Scan
            </button>
          </div>

          {loading ? (
            <div className="muted" style={{ fontSize: 12, padding: "4px 6px" }}>
              Loading sessions…
            </div>
          ) : groupedSessions.length === 0 ? (
            <div className="card muted" style={{ fontSize: 12 }}>
              No sessions recorded yet. Click a GitHub work item below or press <strong>+ Run</strong>.
            </div>
          ) : (
            groupedSessions.map(([repoSlug, repoSessions]) => (
              <div key={`sess-${repoSlug}`} className="repo-group" style={{ marginBottom: 4 }}>
                <div className="repo-group-head">
                  <span className="truncate">{repoSlug}</span>
                  <span>{repoSessions.length}</span>
                </div>
                {repoSessions.map((s) => {
                  const tone = rowTone(s.status);
                  const isSelected = runId === s.id;
                  return (
                    <Link
                      key={s.id}
                      to={`/runs/${s.id}`}
                      className={`ticket-row ${tone} ${isSelected ? "selected" : ""}`}
                    >
                      <div className="between">
                        <span
                          className="mono"
                          style={{ fontSize: 12, fontWeight: 600, color: "var(--state-running)" }}
                        >
                          #{s.ticket_number} · {s.kind}
                        </span>
                        <span className={`badge ${tone}`}>
                          {tone === "running" && <span className="state-dot pulse" />}
                          {s.step || s.status}
                        </span>
                      </div>
                      <div className="truncate" style={{ fontWeight: 500, fontSize: 13 }}>
                        {s.ticket_title || `${s.repo}#${s.ticket_number}`}
                      </div>
                      <div className="between muted" style={{ fontSize: 11.5 }}>
                        <span className="row" style={{ gap: 5 }}>
                          <span>{s.simulation ? "simulation" : s.flow_name}</span>
                          {s.launched_by && s.launched_by !== "developer" && (
                            <span className="badge running" style={{ fontSize: 10, padding: "0 5px" }}>
                              External
                            </span>
                          )}
                        </span>
                        {s.pull_request ? (
                          <span className="mono">PR #{s.pull_request}</span>
                        ) : (
                          <span>{s.issue_type || s.status}</span>
                        )}
                      </div>
                    </Link>
                  );
                })}
              </div>
            ))
          )}
        </div>

        {/* Real GitHub Open Work Items */}
        <div className="repo-group" style={{ marginTop: 4 }}>
          <div className="repo-group-head">
            <span>GitHub Work Items ({tickets.length})</span>
            <span>{workspaces.length} local</span>
          </div>

          {githubError ? (
            <div className="card muted" style={{ fontSize: 12 }}>
              {githubError}
            </div>
          ) : groupedTickets.length === 0 ? (
            <div className="muted" style={{ fontSize: 12, padding: "4px 6px" }}>
              No matching open GitHub work items.
            </div>
          ) : (
            groupedTickets.map(([repoSlug, repoTickets]) => (
              <div key={`gh-${repoSlug}`} className="repo-group" style={{ marginBottom: 4 }}>
                <div className="repo-group-head">
                  <span className="truncate">{repoSlug}</span>
                  <span>{repoTickets.length}</span>
                </div>
                {repoTickets.slice(0, 12).map((t) => (
                  <button
                    key={`${t.repo}#${t.number}`}
                    type="button"
                    className="ticket-row"
                    style={{ textAlign: "left", cursor: "pointer", width: "100%" }}
                    onClick={() => openLaunchForTicket(t)}
                    title={`Start a run for ${t.repo}#${t.number}`}
                  >
                    <div className="between">
                      <span
                        className="mono"
                        style={{ fontSize: 12, fontWeight: 600, color: "var(--state-running)" }}
                      >
                        #{t.number}
                      </span>
                      <span className="badge idle">{t.issue_type || t.tier || "issue"}</span>
                    </div>
                    <div className="truncate" style={{ fontWeight: 500, fontSize: 13 }}>
                      {t.title}
                    </div>
                    <div className="between muted" style={{ fontSize: 11.5 }}>
                      <span>{t.project_fields.Status || t.state}</span>
                      <span style={{ color: "var(--state-running)" }}>Run →</span>
                    </div>
                  </button>
                ))}
              </div>
            ))
          )}
        </div>
      </div>
    </aside>
  );
}
