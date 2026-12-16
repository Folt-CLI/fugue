import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import {
  INITIAL_BACKGROUND_TASKS,
  INITIAL_DECISIONS,
  INITIAL_RUNS,
  type BackgroundAgentTask,
  type DecisionItem,
  type MockRun,
  type StageName,
  type TicketSize,
} from "../data/mockOrchestrator";

export type ThemeId = "bojan-obsidian" | "bojan-daylight";

interface OrchestratorContextValue {
  runs: MockRun[];
  decisions: DecisionItem[];
  tasks: BackgroundAgentTask[];
  tickSec: number;
  theme: ThemeId;
  voiceAlerts: boolean;
  setTheme: (theme: ThemeId) => void;
  setVoiceAlerts: (enabled: boolean) => void;
  resolveDecision: (decisionId: string, resolution: string) => void;
  stopRun: (runId: string) => void;
  stopAllRuns: () => void;
  addReviewComment: (runId: string, file: string, line: number, body: string) => void;
  routeFindingToImplementer: (runId: string, findingId: string) => void;
  launchMockRun: (repo: string, ticketNumber: number, title: string, size: TicketSize) => MockRun;
}

const OrchestratorContext = createContext<OrchestratorContextValue | null>(null);

export function OrchestratorProvider({ children }: { children: ReactNode }) {
  const [runs, setRuns] = useState<MockRun[]>(INITIAL_RUNS);
  const [decisions, setDecisions] = useState<DecisionItem[]>(INITIAL_DECISIONS);
  const [tasks, setTasks] = useState<BackgroundAgentTask[]>(INITIAL_BACKGROUND_TASKS);
  const [tickSec, setTickSec] = useState(0);
  const [theme, setThemeState] = useState<ThemeId>(() => {
    let initial: ThemeId = "bojan-obsidian";
    if (typeof window !== "undefined") {
      const param = new URLSearchParams(window.location.search).get("theme");
      if (param === "daylight") initial = "bojan-daylight";
      else if (param === "dark") initial = "bojan-obsidian";
      else if (window.localStorage.getItem("fugue-theme") === "bojan-daylight") {
        initial = "bojan-daylight";
      }
      document.documentElement.setAttribute("data-theme", initial);
    }
    return initial;
  });
  const [voiceAlerts, setVoiceAlerts] = useState(false);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    window.localStorage.setItem("fugue-theme", theme);
  }, [theme]);

  useEffect(() => {
    const id = window.setInterval(() => setTickSec((s) => s + 1), 1000);
    return () => window.clearInterval(id);
  }, []);

  const setTheme = useCallback((next: ThemeId) => {
    setThemeState(next);
  }, []);

  const speakAlert = useCallback(
    (text: string) => {
      if (!voiceAlerts) return;
      void fetch("/api/voice/speak", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, voice: "bm_george", rate: 1.04 }),
      })
        .then((res) => (res.ok ? res.blob() : null))
        .then((blob) => {
          if (!blob) return;
          const url = URL.createObjectURL(blob);
          const audio = new Audio(url);
          audio.onended = () => URL.revokeObjectURL(url);
          void audio.play().catch(() => {});
        })
        .catch(() => {});
    },
    [voiceAlerts],
  );

  const resolveDecision = useCallback(
    (decisionId: string, resolution: string) => {
      const target = decisions.find((d) => d.id === decisionId);
      if (!target || target.resolved) return;

      setDecisions((prev) =>
        prev.map((d) => (d.id === decisionId ? { ...d, resolved: true, resolution } : d)),
      );

      setRuns((prev) =>
        prev.map((run) => {
          if (run.id !== target.runId) return run;
          const declined = /hold|decline|cancel/i.test(resolution);
          const idx = run.stages.findIndex((s) => s.id === target.stage);
          const nextStages = run.stages.map((st, i) => {
            if (i === idx) {
              return {
                ...st,
                status: declined ? ("waiting" as const) : ("done" as const),
                currentStep: declined ? `Held: ${resolution}` : `Resolved: ${resolution}`,
              };
            }
            if (!declined && i === idx + 1 && st.status === "pending") {
              return { ...st, status: "running" as const };
            }
            return st;
          });
          const hasNextRunning = nextStages.some((s) => s.status === "running");
          const allDone = nextStages.every((s) => s.status === "done");
          return {
            ...run,
            overallStatus: declined
              ? "waiting"
              : allDone
                ? "done"
                : hasNextRunning
                  ? "running"
                  : run.overallStatus,
            stages: nextStages,
          };
        }),
      );

      setTasks((prev) =>
        prev.map((t) =>
          t.runId === target.runId && t.stage === target.stage
            ? { ...t, status: "running", currentStep: `Continuing after: ${resolution}` }
            : t,
        ),
      );

      speakAlert(`Recorded decision for ticket ${target.ticketNumber}: ${resolution}`);
    },
    [decisions, speakAlert],
  );

  const stopRun = useCallback(
    (runId: string) => {
      setRuns((prev) =>
        prev.map((r) => {
          if (r.id !== runId) return r;
          return {
            ...r,
            overallStatus: "stopped",
            stages: r.stages.map((s) =>
              s.status === "running" || s.status === "waiting"
                ? { ...s, status: "failed", currentStep: "Stopped by developer" }
                : s,
            ),
          };
        }),
      );
      setTasks((prev) => prev.filter((t) => t.runId !== runId));
      setDecisions((prev) =>
        prev.map((d) =>
          d.runId === runId && !d.resolved
            ? { ...d, resolved: true, resolution: "Stopped by developer" }
            : d,
        ),
      );
      speakAlert(`Stopped run ${runId}.`);
    },
    [speakAlert],
  );

  const stopAllRuns = useCallback(() => {
    setRuns((prev) =>
      prev.map((r) =>
        r.overallStatus === "running" || r.overallStatus === "waiting"
          ? {
              ...r,
              overallStatus: "stopped",
              stages: r.stages.map((s) =>
                s.status === "running" || s.status === "waiting"
                  ? { ...s, status: "failed", currentStep: "Stopped by developer" }
                  : s,
              ),
            }
          : r,
      ),
    );
    setTasks([]);
    speakAlert("All active runs halted.");
  }, [speakAlert]);

  const addReviewComment = useCallback(
    (runId: string, file: string, line: number, body: string) => {
      const trimmed = body.trim();
      if (!trimmed) return;
      const now = new Date();
      const stamp = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
      setRuns((prev) =>
        prev.map((r) =>
          r.id === runId
            ? {
                ...r,
                inlineComments: [
                  ...r.inlineComments,
                  {
                    id: `ic-${Date.now()}`,
                    file,
                    line,
                    author: "developer",
                    body: trimmed,
                    routedToImplementer: true,
                    createdAt: stamp,
                  },
                ],
              }
            : r,
        ),
      );
    },
    [],
  );

  const routeFindingToImplementer = useCallback((runId: string, findingId: string) => {
    setRuns((prev) =>
      prev.map((r) =>
        r.id === runId
          ? {
              ...r,
              findings: r.findings.map((f) =>
                f.id === findingId ? { ...f, status: "sent_to_implementer" } : f,
              ),
            }
          : r,
      ),
    );
  }, []);

  const launchMockRun = useCallback(
    (repo: string, ticketNumber: number, title: string, size: TicketSize): MockRun => {
      const id = `run-${ticketNumber}-${Date.now().toString(36).slice(-3)}`;
      const stages: MockRun["stages"] =
        size === "M"
          ? [
              { id: "load", label: "Load", status: "done", durationSec: 2, currentStep: "Loaded work item", role: "engine", dependsOn: [] },
              { id: "validate", label: "Validate", status: "done", durationSec: 1, currentStep: "M analysis required", role: "engine", dependsOn: ["load"] },
              { id: "analyse", label: "Analyse", status: "running", durationSec: 12, currentStep: "Drafting architecture options", role: "analyst", tokensIn: 8400, tokensOut: 1900, dependsOn: ["validate"] },
              { id: "select", label: "Select", status: "pending", durationSec: 0, currentStep: "Developer selection", role: "analyst", dependsOn: ["analyse"] },
              { id: "prepare", label: "Prepare", status: "pending", durationSec: 0, currentStep: "Create branch & worktree", role: "engine", dependsOn: ["select"] },
            ]
          : [
              { id: "load", label: "Load", status: "done", durationSec: 1, currentStep: "Loaded work item", role: "engine", dependsOn: [] },
              { id: "prepare", label: "Prepare", status: "done", durationSec: 4, currentStep: "Worktree prepared", role: "engine", dependsOn: ["load"] },
              { id: "implement", label: "Implement", status: "running", durationSec: 9, currentStep: "Editing scoped files", role: "implementer", tokensIn: 6200, tokensOut: 1400, dependsOn: ["prepare"] },
              { id: "verify", label: "Verify", status: "pending", durationSec: 0, currentStep: "Run checks", role: "engine", dependsOn: ["implement"] },
              { id: "review", label: "Review", status: "pending", durationSec: 0, currentStep: "Independent review", role: "reviewer", dependsOn: ["verify"] },
              { id: "merge", label: "Merge", status: "pending", durationSec: 0, currentStep: "Head SHA approval", role: "engine", dependsOn: ["review"] },
            ];
      const activeStage: StageName = size === "M" ? "analyse" : "implement";
      const created: MockRun = {
        id,
        repo,
        ticketNumber,
        ticketTitle: title || `Simulated ${size} work item #${ticketNumber}`,
        issueType: size === "M" ? "Feature" : "Task",
        size,
        ticketStatus: size === "M" ? "S1: In Analysis" : "S4: In Implementation",
        overallStatus: "running",
        branch: `${size === "M" ? "feature" : "task"}/${ticketNumber}-sim`,
        worktree: `.worktrees/${size === "M" ? "feature" : "task"}/${ticketNumber}-sim`,
        stages,
        timeline: [
          { id: `${id}-t1`, stage: "load", label: "load", status: "done", startMin: 7.5, durationMin: 0.3 },
          { id: `${id}-t2`, stage: activeStage, label: `${activeStage} (running)`, status: "running", startMin: 7.8, durationMin: 1.6 },
        ],
        findings: [],
        diffFile: "src/fugue/core/example.py",
        diffLines: [{ oldLine: 1, newLine: 1, kind: "context", text: "# Simulated run in progress…" }],
        inlineComments: [],
        transcripts: [],
      };
      setRuns((prev) => [created, ...prev]);
      setTasks((prev) => [
        {
          id: `agent-${id}`,
          runId: id,
          repo,
          ticketNumber,
          role: size === "M" ? "analyst" : "implementer",
          stage: activeStage,
          currentStep: size === "M" ? "Drafting architecture options" : "Editing scoped files",
          status: "running",
          startedOffsetSec: 5,
        },
        ...prev,
      ]);
      return created;
    },
    [],
  );

  return (
    <OrchestratorContext.Provider
      value={{
        runs,
        decisions,
        tasks,
        tickSec,
        theme,
        voiceAlerts,
        setTheme,
        setVoiceAlerts,
        resolveDecision,
        stopRun,
        stopAllRuns,
        addReviewComment,
        routeFindingToImplementer,
        launchMockRun,
      }}
    >
      {children}
    </OrchestratorContext.Provider>
  );
}

export function useOrchestrator() {
  const ctx = useContext(OrchestratorContext);
  if (!ctx) throw new Error("useOrchestrator must be used inside OrchestratorProvider");
  return ctx;
}
