import type {
  CoreDecisionRecord,
  GithubRepoSummary,
  GithubTicketSummary,
  GithubTicketTreeResponse,
  GithubViewerSummary,
  HistoricalRunSummary,
  LaunchSessionPayload,
  PendingQuestionRecord,
  SessionDiffResponse,
  SessionEventRecord,
  SessionSummary,
  TelemetrySummary,
  WorkspaceRecord,
} from "../types/orchestrator";

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    ...init,
  });
  if (!res.ok) {
    const body = (await res.json().catch(() => ({}))) as { detail?: string };
    throw new Error(body.detail || `Request failed (${res.status})`);
  }
  return (await res.json()) as T;
}

export const api = {
  getViewer: () => fetchJson<GithubViewerSummary>("/api/github/viewer"),

  listWorkspaces: () =>
    fetchJson<{ workspaces: WorkspaceRecord[] }>("/api/workspaces").then((r) => r.workspaces),

  scanWorkspaces: (roots: string[] = []) =>
    fetchJson<{ discovered: WorkspaceRecord[] }>("/api/workspaces/scan", {
      method: "POST",
      body: JSON.stringify({ roots }),
    }).then((r) => r.discovered),

  registerWorkspace: (path: string, projectNumber?: number | null) =>
    fetchJson<{ workspace: WorkspaceRecord }>("/api/workspaces", {
      method: "POST",
      body: JSON.stringify({ path, project_number: projectNumber ?? null }),
    }).then((r) => r.workspace),

  deleteWorkspace: (slug: string) => {
    const [owner, name] = slug.split("/");
    return fetchJson<{ deleted: boolean }>(
      `/api/workspaces/${encodeURIComponent(owner)}/${encodeURIComponent(name)}`,
      { method: "DELETE" },
    );
  },

  pruneWorktrees: (slug: string, removeCleanMerged = true) => {
    const [owner, name] = slug.split("/");
    return fetchJson<{
      pruned_refs: boolean;
      removed: string[];
      skipped: Array<{ path: string; reason: string }>;
    }>(
      `/api/workspaces/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/prune-worktrees`,
      { method: "POST", body: JSON.stringify({ remove_clean_merged: removeCleanMerged }) },
    );
  },

  getMcpStatus: () =>
    fetchJson<{ writes_paused: boolean; endpoint: string; token_required: boolean }>(
      "/api/mcp/status",
    ),

  setMcpWritesPaused: (paused: boolean) =>
    fetchJson<{ writes_paused: boolean; seq: number }>("/api/mcp/writes", {
      method: "POST",
      body: JSON.stringify({ paused }),
    }),

  listTickets: (repo?: string) => {
    const params = new URLSearchParams({ state: "open", limit: "60" });
    if (repo) params.set("repo", repo);
    return fetchJson<{ tickets: GithubTicketSummary[] }>(`/api/github/tickets?${params}`).then(
      (r) => r.tickets,
    );
  },

  listRepos: () =>
    fetchJson<{ repos: GithubRepoSummary[] }>("/api/github/repos?limit=100").then((r) => r.repos),

  getTicketTree: (options: {
    repo?: string;
    state?: "open" | "closed" | "all";
    mode?: "hierarchy" | "dependencies";
    limit?: number;
  }) => {
    const params = new URLSearchParams();
    if (options.repo) params.set("repo", options.repo);
    params.set("state", options.state ?? "open");
    params.set("mode", options.mode ?? "hierarchy");
    params.set("limit", String(options.limit ?? 100));
    return fetchJson<GithubTicketTreeResponse>(`/api/github/ticket-tree?${params}`);
  },

  commentTicket: (repo: string, number: number, body: string) => {
    const [owner, name] = repo.split("/");
    return fetchJson<{ comment: { id: number; author: string; body: string; created_at: string } }>(
      `/api/github/tickets/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/${number}/comments`,
      { method: "POST", body: JSON.stringify({ body }) },
    );
  },

  listSessions: () =>
    fetchJson<{ sessions: SessionSummary[] }>("/api/sessions?limit=100").then((r) => r.sessions),

  getSessionDetail: (sessionId: string) =>
    fetchJson<{
      session: SessionSummary;
      events: SessionEventRecord[];
      questions: PendingQuestionRecord[];
    }>(`/api/sessions/${encodeURIComponent(sessionId)}`),

  getSessionDiff: (sessionId: string) =>
    fetchJson<SessionDiffResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/diff`),

  addReviewComment: (sessionId: string, file: string, line: number, body: string) =>
    fetchJson<{ comment: unknown; routed_to_implementer: boolean; seq: number }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/review-comments`,
      { method: "POST", body: JSON.stringify({ file, line, body }) },
    ),

  launchSession: (payload: LaunchSessionPayload) =>
    fetchJson<{ session: SessionSummary }>("/api/sessions", {
      method: "POST",
      body: JSON.stringify(payload),
    }).then((r) => r.session),

  stopSession: (sessionId: string) =>
    fetchJson<{ session: SessionSummary }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/stop`,
      { method: "POST" },
    ).then((r) => r.session),

  stopAllRuns: () =>
    fetchJson<{ stopped_sessions: string[]; seq: number }>("/api/decisions/stop-all", {
      method: "POST",
    }),

  listDecisions: () =>
    fetchJson<{ decisions: CoreDecisionRecord[]; latest_seq: number }>("/api/decisions"),

  resolveDecision: (decisionId: string, choice: string, expectedHeadSha?: string) =>
    fetchJson<{ decision: CoreDecisionRecord; declined: boolean; seq: number }>(
      `/api/decisions/${encodeURIComponent(decisionId)}/resolve`,
      {
        method: "POST",
        body: JSON.stringify({
          choice,
          expected_head_sha: expectedHeadSha ?? null,
          actor: "developer",
        }),
      },
    ),

  listQuestions: (unresolvedOnly = false) =>
    fetchJson<{ questions: PendingQuestionRecord[] }>(
      `/api/questions?unresolved_only=${unresolvedOnly ? "true" : "false"}`,
    ).then((r) => r.questions),

  answerQuestion: (
    sessionId: string,
    questionId: string,
    values: string[],
    typedMessage = false,
  ) =>
    fetchJson<{ answered: boolean }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/questions/${encodeURIComponent(questionId)}/answer`,
      {
        method: "POST",
        body: JSON.stringify({ values, typed_message: typedMessage }),
      },
    ),

  getTelemetrySummary: () => fetchJson<TelemetrySummary>("/api/telemetry/summary"),

  listHistoricalRuns: () =>
    fetchJson<{ runs: HistoricalRunSummary[] }>("/api/history/runs?limit=60").then((r) => r.runs),

  sendThreadMessage: (sessionId: string, thread: string, text: string) =>
    fetchJson<{ delivered: boolean }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/threads/message`,
      { method: "POST", body: JSON.stringify({ thread, text }) },
    ),
};
