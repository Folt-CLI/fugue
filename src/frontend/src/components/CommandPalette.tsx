import { useEffect, useMemo, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { useNavigate } from "react-router-dom";
import {
  BarChart3,
  Clock3,
  Command,
  FolderTree,
  GitFork,
  Inbox,
  Moon,
  OctagonX,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  Sun,
} from "lucide-react";
import { useOrchestrator } from "../state/OrchestratorContext";

interface PaletteEntry {
  id: string;
  group: string;
  label: string;
  hint: string;
  run: () => void;
}

export function CommandPalette() {
  const {
    sessions,
    decisions,
    tickets,
    theme,
    setTheme,
    mcpWritesPaused,
    toggleMcpWritesPaused,
    stopAllRuns,
    refreshAll,
  } = useOrchestrator();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [cursor, setCursor] = useState(0);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const entries = useMemo<PaletteEntry[]>(() => {
    const items: PaletteEntry[] = [
      {
        id: "nav-inbox",
        group: "Views",
        label: "Go to Decision Inbox",
        hint: "/",
        run: () => navigate("/"),
      },
      {
        id: "nav-github",
        group: "Views",
        label: "Go to GitHub Dependency & Relationship Tree",
        hint: "/github",
        run: () => navigate("/github"),
      },
      {
        id: "nav-timeline",
        group: "Views",
        label: "Go to Execution Timeline",
        hint: "/timeline",
        run: () => navigate("/timeline"),
      },
      {
        id: "nav-usage",
        group: "Views",
        label: "Go to Usage (Per-Stage Time & Tokens)",
        hint: "/usage",
        run: () => navigate("/usage"),
      },
      {
        id: "act-theme",
        group: "Actions",
        label: theme === "bojan-obsidian" ? "Switch to Daylight theme" : "Switch to Dark theme",
        hint: "Theme",
        run: () => setTheme(theme === "bojan-obsidian" ? "bojan-daylight" : "bojan-obsidian"),
      },
      {
        id: "act-mcp",
        group: "Actions",
        label: mcpWritesPaused
          ? "Resume external MCP writes (active mode)"
          : "Pause external MCP writes (read-only kill switch)",
        hint: "MCP",
        run: () => void toggleMcpWritesPaused(),
      },
      {
        id: "act-refresh",
        group: "Actions",
        label: "Refresh sessions, workspaces & GitHub tickets",
        hint: "Sync",
        run: () => void refreshAll(),
      },
      {
        id: "act-stop-all",
        group: "Actions",
        label: "Stop all active runs",
        hint: "Emergency Stop",
        run: () => void stopAllRuns(),
      },
    ];

    for (const d of decisions.filter((x) => !x.resolved)) {
      items.push({
        id: `dec-${d.source}-${d.id}`,
        group: "Open Decisions",
        label: `${d.prompt}`,
        hint: `${d.repo.split("/")[1] || d.repo}#${d.ticketNumber} · ${d.kind}`,
        run: () => navigate(`/?decision=${encodeURIComponent(d.id)}`),
      });
    }

    for (const s of sessions.slice(0, 15)) {
      items.push({
        id: `run-${s.id}`,
        group: "Runs",
        label: `#${s.ticket_number} ${s.ticket_title || s.repo}`,
        hint: `${s.status} · ${s.kind}`,
        run: () => navigate(`/runs/${s.id}`),
      });
    }

    for (const t of tickets.slice(0, 20)) {
      items.push({
        id: `gh-${t.repo}#${t.number}`,
        group: "GitHub Work Items",
        label: `#${t.number} ${t.title}`,
        hint: t.repo,
        run: () => navigate("/github"),
      });
    }

    return items;
  }, [
    decisions,
    mcpWritesPaused,
    navigate,
    refreshAll,
    sessions,
    setTheme,
    stopAllRuns,
    theme,
    tickets,
    toggleMcpWritesPaused,
  ]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return entries.slice(0, 14);
    return entries
      .filter(
        (e) =>
          e.label.toLowerCase().includes(q) ||
          e.hint.toLowerCase().includes(q) ||
          e.group.toLowerCase().includes(q),
      )
      .slice(0, 14);
  }, [entries, query]);

  useEffect(() => {
    setCursor(0);
  }, [query, open]);

  const execute = (entry: PaletteEntry | undefined) => {
    if (!entry) return;
    setOpen(false);
    setQuery("");
    entry.run();
  };

  const iconFor = (entry: PaletteEntry) => {
    if (entry.id === "nav-inbox") return <Inbox size={13} />;
    if (entry.id === "nav-github") return <FolderTree size={13} />;
    if (entry.id === "nav-timeline") return <Clock3 size={13} />;
    if (entry.id === "nav-usage") return <BarChart3 size={13} />;
    if (entry.id === "act-theme")
      return theme === "bojan-obsidian" ? <Sun size={13} /> : <Moon size={13} />;
    if (entry.id === "act-mcp")
      return mcpWritesPaused ? <ShieldAlert size={13} /> : <ShieldCheck size={13} />;
    if (entry.id === "act-refresh") return <RefreshCw size={13} />;
    if (entry.id === "act-stop-all") return <OctagonX size={13} />;
    return <GitFork size={13} />;
  };

  return (
    <Dialog.Root open={open} onOpenChange={setOpen}>
      <Dialog.Trigger asChild>
        <button
          type="button"
          className="btn ghost sm"
          title="Open command palette (Ctrl+K)"
        >
          <Command size={12} />
          <span className="mono" style={{ fontSize: 11 }}>
            Ctrl+K
          </span>
        </button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="rx-dialog-overlay" />
        <Dialog.Content
          className="rx-dialog-content"
          style={{ width: "min(580px, calc(100vw - 32px))", top: "36%" }}
        >
          <Dialog.Title className="sr-only">Command Palette</Dialog.Title>
          <Dialog.Description className="sr-only">
            Jump to views, runs, decisions, or execute quick orchestrator actions.
          </Dialog.Description>
          <div
            className="row"
            style={{
              padding: "10px 14px",
              borderBottom: "1px solid var(--border-subtle)",
              gap: 10,
            }}
          >
            <Search size={15} className="muted" />
            <input
              autoFocus
              className="field-input"
              style={{ border: "none", background: "transparent", padding: "4px 0", boxShadow: "none" }}
              placeholder="Jump to view, #ticket, run, decision, or action…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "ArrowDown") {
                  e.preventDefault();
                  setCursor((c) => Math.min(filtered.length - 1, c + 1));
                } else if (e.key === "ArrowUp") {
                  e.preventDefault();
                  setCursor((c) => Math.max(0, c - 1));
                } else if (e.key === "Enter") {
                  e.preventDefault();
                  execute(filtered[cursor]);
                }
              }}
            />
          </div>

          <div className="panel-body col" style={{ gap: 3, maxHeight: 360, padding: "8px 10px" }}>
            {filtered.length === 0 ? (
              <div className="muted" style={{ padding: 16, textAlign: "center", fontSize: 13 }}>
                No matching views, runs, or commands.
              </div>
            ) : (
              filtered.map((entry, idx) => (
                <button
                  key={entry.id}
                  type="button"
                  className={`palette-item ${idx === cursor ? "active" : ""}`}
                  onMouseEnter={() => setCursor(idx)}
                  onClick={() => execute(entry)}
                >
                  <span className="row truncate" style={{ gap: 8, minWidth: 0 }}>
                    <span className="muted">{iconFor(entry)}</span>
                    <span className="truncate">{entry.label}</span>
                  </span>
                  <span className="mono muted" style={{ fontSize: 11, flexShrink: 0 }}>
                    {entry.group} · {entry.hint}
                  </span>
                </button>
              ))
            )}
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
