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
export type StreamStatus = "connecting" | "live" | "offline";

interface CoreDecisionPayload {
  id: string;
  run_id: string;
  repo: string;
  ticket_number: number;
  ticket_title: string;
  kind: DecisionItem["kind"];
  stage: StageName;
  asked_by: string;
  prompt: string;
  summary: string;
  options: Array<{ id: string; label: string; detail?: string; recommended?: boolean }>;
  head_sha?: string | null;
  pr_number?: number | null;
  checks_summary?: string | null;
  review_verdict?: string | null;
  created_at: string;
  resolved: boolean;
  resolution?: { option_id: string; option_label: string } | null;
}

function mapCoreDecision(raw: CoreDecisionPayload): DecisionItem {
  return {
    id: raw.id,
    runId: raw.run_id,
    repo: raw.repo,
    ticketNumber: raw.ticket_number,
    ticketTitle: raw.ticket_title,
    kind: raw.kind,
    stage: raw.stage,
    askedBy: raw.asked_by,
    prompt: raw.prompt,
    summary: raw.summary,
    options: raw.options,
    headSha: raw.head_sha ?? undefined,
    prNumber: raw.pr_number ?? undefined,
    checksSummary: raw.checks_summary ?? undefined,
    reviewVerdict: raw.review_verdict ?? undefined,
    createdAt: raw.created_at.includes("T")
      ? raw.created_at.slice(11, 16)
      : raw.created_at,
    resolved: raw.resolved,
    resolution: raw.resolution?.option_label,
  };
}

interface OrchestratorContextValue {
  runs: MockRun[];
  decisions: DecisionItem[];
  tasks: BackgroundAgentTask[];
  tickSec: number;
  theme: ThemeId;
  voiceAlerts: boolean;
  streamStatus: StreamStatus;
  lastEventSeq: number;
  setTheme: (theme: ThemeId) => void;
  setVoiceAlerts: (enabled: boolean) => void;
  resolveDecision: (decisionId: string, choice: string) => Promise<string | null>;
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
  const [streamStatus, setStreamStatus] = useState<StreamStatus>("connecting");
  const [lastEventSeq, setLastEventSeq] = useState(0);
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

  const applyDecisionOutcome = useCallback(
    (item: DecisionItem, declined: boolean) => {
      setDecisions((prev) => {
        const exists = prev.some((d) => d.id === item.id);
        return exists ? prev.map((d) => (d.id === item.id ? item : d)) : [item, ...prev];
      });
      if (!item.resolved) return;

      const resolutionLabel = item.resolution ?? "";
      setRuns((prev) =>
        prev.map((run) => {
          if (run.id !== item.runId) return run;
          const idx = run.stages.findIndex((s) => s.id === item.stage);
          const nextStages = run.stages.map((st, i) => {
            if (i === idx) {
              return {
                ...st,
                status: declined ? ("waiting" as const) : ("done" as const),
                currentStep: declined
                  ? `Held: ${resolutionLabel}`
                  : `Resolved: ${resolutionLabel}`,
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
          t.runId === item.runId && t.stage === item.stage
            ? { ...t, status: "running", currentStep: `Continuing after: ${resolutionLabel}` }
            : t,
        ),
      );
    },
    [],
  );

  // Connect to persisted sequence-numbered SSE stream (native Last-Event-ID resume).
  useEffect(() => {
    if (typeof window === "undefined" || typeof EventSource === "undefined") {
      setStreamStatus("offline");
      return;
    }

    let cancelled = false;
    let source: EventSource | null = null;

    void fetch("/api/decisions")
      .then((res) => (res.ok ? res.json() : null))
      .then((data: { decisions?: CoreDecisionPayload[]; latest_seq?: number } | null) => {
        if (cancelled) return;
        if (!data) {
          setStreamStatus("offline");
          return;
        }
        if (Array.isArray(data.decisions) && data.decisions.length > 0) {
          setDecisions(data.decisions.map(mapCoreDecision));
        }
        if (typeof data.latest_seq === "number") {
          setLastEventSeq(data.latest_seq);
        }

        const startSeq = typeof data.latest_seq === "number" ? data.latest_seq : 0;
        source = new EventSource(`/api/events/global?after_seq=${startSeq}`);
        source.onopen = () => {
          if (!cancelled) setStreamStatus("live");
        };
        source.onerror = () => {
          if (!cancelled) setStreamStatus("offline");
        };

        const trackSeq = (ev: MessageEvent<string>) => {
          const parsedId = Number.parseInt(ev.lastEventId || "", 10);
          if (Number.isFinite(parsedId) && parsedId > 0) {
            setLastEventSeq((prev) => Math.max(prev, parsedId));
          }
        };

        source.addEventListener("decision_created", (ev) => {
          const msg = ev as MessageEvent<string>;
          trackSeq(msg);
          try {
            const payload = JSON.parse(msg.data) as { decision?: CoreDecisionPayload };
            if (payload.decision) {
              applyDecisionOutcome(mapCoreDecision(payload.decision), false);
            }
          } catch {
            // Ignore malformed event frames
          }
        });

        source.addEventListener("decision_resolved", (ev) => {
          const msg = ev as MessageEvent<string>;
          trackSeq(msg);
          try {
            const payload = JSON.parse(msg.data) as {
              decision?: CoreDecisionPayload;
              declined?: boolean;
            };
            if (payload.decision) {
              applyDecisionOutcome(mapCoreDecision(payload.decision), Boolean(payload.declined));
            }
          } catch {
            // Ignore malformed event frames
          }
        });

        source.addEventListener("runs_stopped", (ev) => {
          const msg = ev as MessageEvent<string>;
          trackSeq(msg);
          setTasks([]);
        });
      })
      .catch(() => {
        if (!cancelled) setStreamStatus("offline");
      });

    return () => {
      cancelled = true;
      source?.close();
    };
  }, [applyDecisionOutcome]);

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
    async (decisionId: string, choice: string): Promise<string | null> => {
      const target = decisions.find((d) => d.id === decisionId);
      if (!target || target.resolved) return null;

      // Forward decision resolution to fugue.core.decisions via backend POST command.
      if (streamStatus === "live") {
        try {
          const res = await fetch(`/api/decisions/${encodeURIComponent(decisionId)}/resolve`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              choice,
              expected_head_sha: target.headSha ?? null,
              actor: "developer",
            }),
          });
          if (res.ok) {
            const payload = (await res.json()) as {
              decision: CoreDecisionPayload;
              declined: boolean;
              seq?: number;
            };
            if (typeof payload.seq === "number") {
              setLastEventSeq((prev) => Math.max(prev, payload.seq ?? prev));
            }
            const mapped = mapCoreDecision(payload.decision);
            applyDecisionOutcome(mapped, payload.declined);
            speakAlert(
              `Recorded decision for ticket ${mapped.ticketNumber}: ${mapped.resolution ?? choice}`,
            );
            return null;
          }
          if (res.status === 400 || res.status === 409) {
            const err = (await res.json().catch(() => ({}))) as { detail?: string };
            return err.detail ?? "Decision rejected by core policy.";
          }
        } catch {
          // Fall through to local preview update when backend is unavailable
        }
      }

      const matched = target.options.find((o) => o.id === choice || o.label === choice);
      const label = matched?.label ?? choice;
      const updated: DecisionItem = { ...target, resolved: true, resolution: label };
      applyDecisionOutcome(updated, false);
      speakAlert(`Recorded decision for ticket ${target.ticketNumber}: ${label}`);
      return null;
    },
    [decisions, streamStatus, applyDecisionOutcome, speakAlert],
  );

  const stopRun = useCallback(
    (runId: string) => {
      if (streamStatus === "live") {
        void fetch(`/api/sessions/${encodeURIComponent(runId)}/stop`, { method: "POST" }).catch(
          () => {},
        );
      }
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
    [streamStatus, speakAlert],
  );

  const stopAllRuns = useCallback(() => {
    if (streamStatus === "live") {
      void fetch("/api/decisions/stop-all", { method: "POST" }).catch(() => {});
    }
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
  }, [streamStatus, speakAlert]);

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
        streamStatus,
        lastEventSeq,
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
