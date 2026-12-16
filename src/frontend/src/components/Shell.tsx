import type { ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import {
  BarChart3,
  Clock3,
  FolderTree,
  GitFork,
  Inbox,
  Moon,
  OctagonX,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sun,
  Volume2,
  VolumeX,
} from "lucide-react";
import { useOrchestrator } from "../state/OrchestratorContext";
import { CommandPalette } from "./CommandPalette";
import { LeftRail } from "./LeftRail";
import { RightDecisionRail } from "./RightDecisionRail";
import { TaskTray } from "./TaskTray";
import { WorkspacesDrawer } from "./WorkspacesDrawer";

export function Shell({ children }: { children: ReactNode }) {
  const {
    sessions,
    decisions,
    viewer,
    theme,
    setTheme,
    voiceAlerts,
    setVoiceAlerts,
    mcpWritesPaused,
    toggleMcpWritesPaused,
    stopAllRuns,
    refreshAll,
    streamStatus,
    lastEventSeq,
  } = useOrchestrator();
  const location = useLocation();
  const pendingCount = decisions.filter((d) => !d.resolved).length;
  const activeCount = sessions.filter((s) =>
    ["queued", "running", "waiting", "held"].includes(s.status),
  ).length;
  const defaultRunId = sessions[0]?.id;
  const hideRightRail = location.pathname === "/" || location.pathname.startsWith("/github");

  return (
    <div className="orch-shell">
      <header className="orch-topbar">
        <Link to="/" className="orch-brand">
          <span className="orch-brand-mark">Fugue</span>
          <span className="orch-brand-meta">
            {streamStatus === "live"
              ? `SSE Live · seq #${lastEventSeq}`
              : streamStatus === "connecting"
                ? "Connecting to backend…"
                : "Backend offline"}
            {viewer?.connected ? ` · @${viewer.login}` : ""}
          </span>
        </Link>

        <nav className="orch-nav" aria-label="Primary views">
          <NavLink
            to="/"
            end
            className={({ isActive }) => `orch-nav-link ${isActive ? "active" : ""}`}
          >
            <Inbox size={14} />
            Decision Inbox
            {pendingCount > 0 && <span className="orch-nav-count">{pendingCount}</span>}
          </NavLink>
          <NavLink
            to="/github"
            className={({ isActive }) => `orch-nav-link ${isActive ? "active" : ""}`}
          >
            <FolderTree size={14} />
            GitHub
          </NavLink>
          <NavLink
            to={defaultRunId ? `/runs/${defaultRunId}` : "/runs/none"}
            className={() =>
              `orch-nav-link ${location.pathname.startsWith("/runs/") ? "active" : ""}`
            }
          >
            <GitFork size={14} />
            Workflow Graph
          </NavLink>
          <NavLink
            to="/timeline"
            className={({ isActive }) => `orch-nav-link ${isActive ? "active" : ""}`}
          >
            <Clock3 size={14} />
            Execution Timeline
          </NavLink>
          <NavLink
            to="/usage"
            className={({ isActive }) => `orch-nav-link ${isActive ? "active" : ""}`}
          >
            <BarChart3 size={14} />
            Usage
          </NavLink>
        </nav>

        <div className="row" style={{ gap: 6 }}>
          <CommandPalette />
          <WorkspacesDrawer />

          <button
            type="button"
            className={`btn sm ${mcpWritesPaused ? "warn" : ""}`}
            onClick={() => void toggleMcpWritesPaused()}
            title={
              mcpWritesPaused
                ? "External MCP writes are PAUSED (read-only). Click to re-enable."
                : "External MCP agents can execute and decide. Click to pause MCP writes."
            }
          >
            {mcpWritesPaused ? <ShieldAlert size={13} /> : <ShieldCheck size={13} />}
            {mcpWritesPaused ? "MCP: Read-only" : "MCP: Active"}
          </button>

          <button
            type="button"
            className="btn ghost sm"
            onClick={() => void refreshAll()}
            title="Refresh sessions, workspaces, and GitHub work items"
          >
            <RefreshCw size={13} />
          </button>

          <button
            type="button"
            className="btn stop sm"
            disabled={activeCount === 0}
            onClick={() => void stopAllRuns()}
            title="Always-available stop control for all active runs"
          >
            <OctagonX size={13} /> Stop ({activeCount})
          </button>

          <button
            type="button"
            className={`btn sm ${voiceAlerts ? "primary" : ""}`}
            onClick={() => setVoiceAlerts(!voiceAlerts)}
            title="Toggle spoken attention alerts via local voice service"
          >
            {voiceAlerts ? <Volume2 size={13} /> : <VolumeX size={13} />}
            {voiceAlerts ? "Alerts On" : "Alerts Off"}
          </button>

          <button
            type="button"
            className="btn sm"
            onClick={() =>
              setTheme(theme === "bojan-obsidian" ? "bojan-daylight" : "bojan-obsidian")
            }
            title="Toggle dark / daylight theme"
          >
            {theme === "bojan-obsidian" ? <Sun size={13} /> : <Moon size={13} />}
            {theme === "bojan-obsidian" ? "Daylight" : "Dark"}
          </button>
        </div>
      </header>

      <div className={`orch-zones ${hideRightRail ? "no-right-rail" : ""}`}>
        <LeftRail />
        <main className="orch-centre">{children}</main>
        {!hideRightRail && <RightDecisionRail />}
      </div>

      <TaskTray />
    </div>
  );
}
