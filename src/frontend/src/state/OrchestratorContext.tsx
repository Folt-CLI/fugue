import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { api } from "../api/client";
import type {
  CoreDecisionRecord,
  DecisionKind,
  GithubTicketSummary,
  GithubViewerSummary,
  HistoricalRunSummary,
  InboxDecision,
  LaunchSessionPayload,
  PendingQuestionRecord,
  SessionSummary,
  TelemetrySummary,
  WorkspaceRecord,
} from "../types/orchestrator";

export type ThemeId = "bojan-obsidian" | "bojan-daylight";
export type StreamStatus = "connecting" | "live" | "offline";

function formatShortTime(iso: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 5);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function inferQuestionKind(q: PendingQuestionRecord): DecisionKind {
  const hay = `${q.text} ${q.tags.join(" ")}`.toLowerCase();
  if (hay.includes("merge") && hay.includes("approve")) return "merge_approval";
  if (hay.includes("permission") || hay.includes("allow command")) return "permission";
  if (q.kind === "select" || hay.includes("solution") || hay.includes("select")) {
    return "solution_selection";
  }
  return "question";
}

function mapCoreDecision(raw: CoreDecisionRecord): InboxDecision {
  return {
    id: raw.id,
    source: "decision",
    sessionId: raw.run_id,
    repo: raw.repo,
    ticketNumber: raw.ticket_number,
    kind: raw.kind,
    stage: raw.stage,
    askedBy: raw.asked_by,
    prompt: raw.prompt,
    summary: raw.summary,
    options: raw.options,
    allowFreeText: false,
    headSha: raw.head_sha ?? undefined,
    prNumber: raw.pr_number ?? undefined,
    checksSummary: raw.checks_summary ?? undefined,
    reviewVerdict: raw.review_verdict ?? undefined,
    createdAt: formatShortTime(raw.created_at),
    resolved: raw.resolved,
    resolution: raw.resolution?.option_label,
    resolvedBy: raw.resolution?.selected_by || raw.approval_binding?.approved_by,
  };
}

function mapPendingQuestion(
  q: PendingQuestionRecord,
  sessionsById: Map<string, SessionSummary>,
): InboxDecision {
  const session = sessionsById.get(q.session_id);
  const shaMatch = q.body.match(/Head commit\s+([0-9a-f]{7,40})/i);
  const prMatch = q.body.match(/Pull request \[?#(\d+)/i);
  const answerVals = q.answer_payload?.values;
  const resolution =
    Array.isArray(answerVals) && answerVals.length > 0
      ? answerVals.map(String).join(", ")
      : undefined;

  return {
    id: q.question_id,
    source: "question",
    sessionId: q.session_id,
    repo: session?.repo ?? "local",
    ticketNumber: session?.ticket_number ?? 0,
    kind: inferQuestionKind(q),
    stage: session?.step || q.thread || "flow",
    askedBy: q.asked_by || q.thread || "orchestrator",
    prompt: q.text,
    summary: q.body,
    options: q.options.map((opt) => ({
      id: opt,
      label: opt,
      recommended: Boolean(q.default && opt === q.default),
    })),
    allowFreeText: q.kind === "chat" || q.options.length === 0 || Boolean(q.other),
    headSha: shaMatch?.[1],
    prNumber: prMatch ? Number.parseInt(prMatch[1], 10) : session?.pull_request ?? undefined,
    createdAt: formatShortTime(q.created_at),
    resolved: q.resolved,
    resolution,
  };
}

interface OrchestratorContextValue {
  sessions: SessionSummary[];
  decisions: InboxDecision[];
  workspaces: WorkspaceRecord[];
  tickets: GithubTicketSummary[];
  viewer: GithubViewerSummary | null;
  telemetry: TelemetrySummary | null;
  historicalRuns: HistoricalRunSummary[];
  loading: boolean;
  error: string | null;
  githubError: string | null;
  tickSec: number;
  theme: ThemeId;
  voiceAlerts: boolean;
  mcpWritesPaused: boolean;
  streamStatus: StreamStatus;
  lastEventSeq: number;
  setTheme: (theme: ThemeId) => void;
  setVoiceAlerts: (enabled: boolean) => void;
  toggleMcpWritesPaused: () => Promise<void>;
  refreshAll: () => Promise<void>;
  scanWorkspaces: () => Promise<void>;
  launchSession: (payload: LaunchSessionPayload) => Promise<SessionSummary>;
  resolveDecision: (
    item: InboxDecision,
    choice: string,
    typedMessage?: boolean,
  ) => Promise<string | null>;
  stopSession: (sessionId: string) => Promise<void>;
  stopAllRuns: () => Promise<void>;
}

const OrchestratorContext = createContext<OrchestratorContextValue | null>(null);

export function OrchestratorProvider({ children }: { children: ReactNode }) {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [coreDecisions, setCoreDecisions] = useState<CoreDecisionRecord[]>([]);
  const [questions, setQuestions] = useState<PendingQuestionRecord[]>([]);
  const [workspaces, setWorkspaces] = useState<WorkspaceRecord[]>([]);
  const [tickets, setTickets] = useState<GithubTicketSummary[]>([]);
  const [viewer, setViewer] = useState<GithubViewerSummary | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetrySummary | null>(null);
  const [historicalRuns, setHistoricalRuns] = useState<HistoricalRunSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [githubError, setGithubError] = useState<string | null>(null);
  const [tickSec, setTickSec] = useState(0);
  const [mcpWritesPaused, setMcpWritesPaused] = useState(false);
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

  const refreshTelemetry = useCallback(async () => {
    try {
      const [tel, hist] = await Promise.all([
        api.getTelemetrySummary(),
        api.listHistoricalRuns(),
      ]);
      setTelemetry(tel);
      setHistoricalRuns(hist);
    } catch {
      // Keep prior telemetry on transient errors
    }
  }, []);

  const refreshAll = useCallback(async () => {
    setError(null);
    try {
      const [sessRes, decRes, qRes, wsRes, viewerRes, mcpRes] = await Promise.all([
        api.listSessions(),
        api.listDecisions(),
        api.listQuestions(false),
        api.listWorkspaces(),
        api.getViewer().catch(() => null),
        api.getMcpStatus().catch(() => null),
      ]);
      setSessions(sessRes);
      setCoreDecisions(decRes.decisions);
      setLastEventSeq((prev) => Math.max(prev, decRes.latest_seq));
      setQuestions(qRes);
      setWorkspaces(wsRes);
      setViewer(viewerRes);
      if (mcpRes) setMcpWritesPaused(mcpRes.writes_paused);
      void refreshTelemetry();

      if (viewerRes?.connected) {
        setGithubError(null);
        try {
          const ticketList = await api.listTickets();
          setTickets(ticketList);
        } catch (err) {
          setGithubError(err instanceof Error ? err.message : "Failed to load GitHub work items");
        }
      } else {
        setTickets([]);
        setGithubError(
          viewerRes?.error ||
            "GitHub not connected. Set GITHUB_TOKEN or authenticate with `gh auth login`.",
        );
      }
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Unable to reach the local Fugue backend on 127.0.0.1.",
      );
    } finally {
      setLoading(false);
    }
  }, [refreshTelemetry]);

  // Initial load + persisted SSE stream subscription with native Last-Event-ID resume.
  useEffect(() => {
    let cancelled = false;
    let source: EventSource | null = null;

    void refreshAll().then(() => {
      if (cancelled || typeof EventSource === "undefined") return;
      source = new EventSource("/api/events/global");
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

      const upsertSession = (session: SessionSummary) => {
        setSessions((prev) => {
          const exists = prev.some((s) => s.id === session.id);
          return exists
            ? prev.map((s) => (s.id === session.id ? session : s))
            : [session, ...prev];
        });
      };

      source.addEventListener("session_created", (ev) => {
        const msg = ev as MessageEvent<string>;
        trackSeq(msg);
        try {
          const data = JSON.parse(msg.data) as { session?: SessionSummary };
          if (data.session) upsertSession(data.session);
          void refreshTelemetry();
        } catch {
          // ignore
        }
      });

      source.addEventListener("session_updated", (ev) => {
        const msg = ev as MessageEvent<string>;
        trackSeq(msg);
        try {
          const data = JSON.parse(msg.data) as { session?: SessionSummary };
          if (data.session) upsertSession(data.session);
          void refreshTelemetry();
        } catch {
          // ignore
        }
      });

      source.addEventListener("session_deleted", (ev) => {
        const msg = ev as MessageEvent<string>;
        trackSeq(msg);
        try {
          const data = JSON.parse(msg.data) as { session_id?: string };
          if (data.session_id) {
            setSessions((prev) => prev.filter((s) => s.id !== data.session_id));
          }
          void refreshTelemetry();
        } catch {
          // ignore
        }
      });

      source.addEventListener("question_pending", (ev) => {
        const msg = ev as MessageEvent<string>;
        trackSeq(msg);
        try {
          const data = JSON.parse(msg.data) as {
            question?: PendingQuestionRecord;
            session?: SessionSummary;
          };
          if (data.session) upsertSession(data.session);
          if (data.question) {
            const q = data.question;
            setQuestions((prev) => {
              const exists = prev.some((item) => item.question_id === q.question_id);
              return exists
                ? prev.map((item) => (item.question_id === q.question_id ? q : item))
                : [q, ...prev];
            });
            speakAlert(`Decision needed: ${q.text}`);
          }
        } catch {
          // ignore
        }
      });

      source.addEventListener("question_resolved", (ev) => {
        const msg = ev as MessageEvent<string>;
        trackSeq(msg);
        try {
          const data = JSON.parse(msg.data) as {
            question_id?: string;
            session?: SessionSummary;
          };
          if (data.session) upsertSession(data.session);
          if (data.question_id) {
            setQuestions((prev) =>
              prev.map((q) =>
                q.question_id === data.question_id ? { ...q, resolved: true } : q,
              ),
            );
          }
        } catch {
          // ignore
        }
      });

      source.addEventListener("decision_created", (ev) => {
        const msg = ev as MessageEvent<string>;
        trackSeq(msg);
        try {
          const data = JSON.parse(msg.data) as { decision?: CoreDecisionRecord };
          if (data.decision) {
            const d = data.decision;
            setCoreDecisions((prev) => {
              const exists = prev.some((item) => item.id === d.id);
              return exists ? prev.map((item) => (item.id === d.id ? d : item)) : [d, ...prev];
            });
            speakAlert(`Decision needed: ${d.prompt}`);
          }
        } catch {
          // ignore
        }
      });

      source.addEventListener("decision_resolved", (ev) => {
        const msg = ev as MessageEvent<string>;
        trackSeq(msg);
        try {
          const data = JSON.parse(msg.data) as { decision?: CoreDecisionRecord };
          if (data.decision) {
            const d = data.decision;
            setCoreDecisions((prev) =>
              prev.map((item) => (item.id === d.id ? d : item)),
            );
          }
        } catch {
          // ignore
        }
      });

      source.addEventListener("runs_stopped", (ev) => {
        const msg = ev as MessageEvent<string>;
        trackSeq(msg);
        void refreshAll();
      });

      source.addEventListener("mcp_writes_changed", (ev) => {
        const msg = ev as MessageEvent<string>;
        trackSeq(msg);
        try {
          const data = JSON.parse(msg.data) as { writes_paused?: boolean };
          if (typeof data.writes_paused === "boolean") {
            setMcpWritesPaused(data.writes_paused);
          }
        } catch {
          // ignore
        }
      });
    });

    return () => {
      cancelled = true;
      source?.close();
    };
  }, [refreshAll, refreshTelemetry, speakAlert]);

  const decisions = useMemo<InboxDecision[]>(() => {
    const byId = new Map(sessions.map((s) => [s.id, s]));
    const mappedCore = coreDecisions.map(mapCoreDecision);
    const mappedQuestions = questions.map((q) => mapPendingQuestion(q, byId));
    return [...mappedCore, ...mappedQuestions];
  }, [coreDecisions, questions, sessions]);

  const setTheme = useCallback((next: ThemeId) => {
    setThemeState(next);
  }, []);

  const toggleMcpWritesPaused = useCallback(async () => {
    const next = !mcpWritesPaused;
    const res = await api.setMcpWritesPaused(next);
    setMcpWritesPaused(res.writes_paused);
    setLastEventSeq((prev) => Math.max(prev, res.seq));
  }, [mcpWritesPaused]);

  const scanWorkspaces = useCallback(async () => {
    await api.scanWorkspaces();
    await refreshAll();
  }, [refreshAll]);

  const launchSession = useCallback(
    async (payload: LaunchSessionPayload): Promise<SessionSummary> => {
      const created = await api.launchSession(payload);
      setSessions((prev) => [created, ...prev.filter((s) => s.id !== created.id)]);
      void refreshTelemetry();
      return created;
    },
    [refreshTelemetry],
  );

  const resolveDecision = useCallback(
    async (
      item: InboxDecision,
      choice: string,
      typedMessage = false,
    ): Promise<string | null> => {
      try {
        if (item.source === "decision") {
          const res = await api.resolveDecision(item.id, choice, item.headSha);
          setCoreDecisions((prev) =>
            prev.map((d) => (d.id === res.decision.id ? res.decision : d)),
          );
          setLastEventSeq((prev) => Math.max(prev, res.seq));
          speakAlert(`Recorded decision for ticket ${item.ticketNumber}.`);
          return null;
        }
        await api.answerQuestion(item.sessionId, item.id, [choice], typedMessage);
        setQuestions((prev) =>
          prev.map((q) =>
            q.question_id === item.id
              ? { ...q, resolved: true, answer_payload: { values: [choice] } }
              : q,
          ),
        );
        speakAlert(`Answered prompt for ticket ${item.ticketNumber}.`);
        return null;
      } catch (err) {
        return err instanceof Error ? err.message : "Failed to submit decision.";
      }
    },
    [speakAlert],
  );

  const stopSession = useCallback(
    async (sessionId: string) => {
      const updated = await api.stopSession(sessionId);
      setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
      void refreshTelemetry();
      speakAlert("Session stopped.");
    },
    [refreshTelemetry, speakAlert],
  );

  const stopAllRuns = useCallback(async () => {
    await api.stopAllRuns();
    await refreshAll();
    speakAlert("All active runs halted.");
  }, [refreshAll, speakAlert]);

  return (
    <OrchestratorContext.Provider
      value={{
        sessions,
        decisions,
        workspaces,
        tickets,
        viewer,
        telemetry,
        historicalRuns,
        loading,
        error,
        githubError,
        tickSec,
        theme,
        voiceAlerts,
        mcpWritesPaused,
        streamStatus,
        lastEventSeq,
        setTheme,
        setVoiceAlerts,
        toggleMcpWritesPaused,
        refreshAll,
        scanWorkspaces,
        launchSession,
        resolveDecision,
        stopSession,
        stopAllRuns,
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
