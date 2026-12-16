import type { ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import {
  BarChart3,
  Clock3,
  GitFork,
  Inbox,
  Moon,
  OctagonX,
  Sun,
  Volume2,
  VolumeX,
} from "lucide-react";
import { useOrchestrator } from "../state/OrchestratorContext";
import { LeftRail } from "./LeftRail";
import { RightDecisionRail } from "./RightDecisionRail";
import { TaskTray } from "./TaskTray";

export function Shell({ children }: { children: ReactNode }) {
  const {
    runs,
    decisions,
    theme,
    setTheme,
    voiceAlerts,
    setVoiceAlerts,
    stopAllRuns,
    streamStatus,
    lastEventSeq,
  } = useOrchestrator();
  const location = useLocation();
  const pendingCount = decisions.filter((d) => !d.resolved).length;
  const activeCount = runs.filter(
    (r) => r.overallStatus === "running" || r.overallStatus === "waiting",
  ).length;
  const defaultRunId = runs[0]?.id ?? "run-402";
  // When already viewing the full-page Decision Inbox at "/", hide the duplicate right rail.
  const isHomeInbox = location.pathname === "/";

  return (
    <div className="orch-shell">
      <header className="orch-topbar">
        <Link to="/" className="orch-brand">
          <span className="orch-brand-mark">Fugue</span>
          <span className="orch-brand-meta">
            {streamStatus === "live"
              ? `SSE Live · seq #${lastEventSeq}`
              : "Personal Orchestrator"}
          </span>
        </Link>

        <nav className="orch-nav" aria-label="Primary views">
          <NavLink
            to="/"
            end
            className={({ isActive }) => `orch-nav-link ${isActive ? "active" : ""}`}
          >
            <Inbox size={13} />
            Decision Inbox
            {pendingCount > 0 && <span className="orch-nav-count">{pendingCount}</span>}
          </NavLink>
          <NavLink
            to={`/runs/${defaultRunId}`}
            className={() =>
              `orch-nav-link ${location.pathname.startsWith("/runs/") ? "active" : ""}`
            }
          >
            <GitFork size={13} />
            Workflow Graph
          </NavLink>
          <NavLink
            to="/timeline"
            className={({ isActive }) => `orch-nav-link ${isActive ? "active" : ""}`}
          >
            <Clock3 size={13} />
            Execution Timeline
          </NavLink>
          <NavLink
            to="/usage"
            className={({ isActive }) => `orch-nav-link ${isActive ? "active" : ""}`}
          >
            <BarChart3 size={13} />
            Usage
          </NavLink>
        </nav>

        <div className="row" style={{ gap: 8 }}>
          <button
            type="button"
            className="btn stop sm"
            disabled={activeCount === 0}
            onClick={stopAllRuns}
            title="Always-available emergency stop for all running agents"
          >
            <OctagonX size={12} /> Stop ({activeCount})
          </button>

          <button
            type="button"
            className={`btn sm ${voiceAlerts ? "primary" : ""}`}
            onClick={() => setVoiceAlerts(!voiceAlerts)}
            title="Toggle spoken attention alerts via local voice service"
          >
            {voiceAlerts ? <Volume2 size={12} /> : <VolumeX size={12} />}
            {voiceAlerts ? "Alerts On" : "Alerts Off"}
          </button>

          <button
            type="button"
            className="btn sm"
            onClick={() => setTheme(theme === "bojan-obsidian" ? "bojan-daylight" : "bojan-obsidian")}
            title="Toggle dark / daylight theme"
          >
            {theme === "bojan-obsidian" ? <Sun size={12} /> : <Moon size={12} />}
            {theme === "bojan-obsidian" ? "Daylight" : "Dark"}
          </button>
        </div>
      </header>

      <div className={`orch-zones ${isHomeInbox ? "no-right-rail" : ""}`}>
        <LeftRail />
        <main className="orch-centre">{children}</main>
        {!isHomeInbox && <RightDecisionRail />}
      </div>

      <TaskTray />
    </div>
  );
}
