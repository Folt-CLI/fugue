/**
 * Strongly typed models matching the live FastAPI + `fugue.core` backend API.
 * Uses GLOSSARY.md terminology strictly; zero mock datasets.
 */

export type SessionKind = "logic" | "unit" | "run" | "question" | "delivery";
export type SessionStatus =
  | "queued"
  | "running"
  | "waiting"
  | "held"
  | "stopped"
  | "finished"
  | "failed";

export type StageStatus = "pending" | "running" | "waiting" | "done" | "failed";

export interface StepPart {
  name: string;
  status: string;
  detail?: string;
}

export interface StepProgress {
  name: string;
  status: "pending" | "running" | "done" | "failed";
  detail: string;
  parts: StepPart[];
}

export interface SessionSummary {
  id: string;
  kind: SessionKind;
  repo: string;
  workspace_path: string;
  ticket_number: number;
  ticket_title: string;
  issue_type: string;
  flow_name: string;
  status: SessionStatus;
  step: string;
  position: number;
  total_steps: number;
  steps: StepProgress[];
  active_agents: string[];
  held_agents: string[];
  agents_with_logs: string[];
  worktree_path: string;
  branch: string;
  pull_request: number | null;
  pending_questions: number;
  auto: boolean;
  simulation: boolean;
  provider_override: string | null;
  launched_by?: string;
  error: string;
  created_at: string;
  updated_at: string;
}

export interface SessionEventRecord {
  seq: number;
  session_id: string;
  kind: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface PendingQuestionRecord {
  question_id: string;
  session_id: string;
  thread: string;
  kind: "ask" | "select" | "chat" | "form";
  text: string;
  body: string;
  tags: string[];
  asked_by: string;
  options: string[];
  default: string;
  selected: string[];
  other: string | null;
  placeholder: string;
  fields: Array<Record<string, unknown>>;
  submit: string;
  created_at: string;
  resolved: boolean;
  answer_payload: Record<string, unknown> | null;
}

export type DecisionKind =
  | "question"
  | "solution_selection"
  | "merge_approval"
  | "permission";

export interface DecisionOption {
  id: string;
  label: string;
  detail?: string;
  recommended?: boolean;
}

export interface CoreDecisionRecord {
  id: string;
  run_id: string;
  repo: string;
  ticket_number: number;
  ticket_title: string;
  kind: DecisionKind;
  stage: string;
  asked_by: string;
  prompt: string;
  summary: string;
  options: DecisionOption[];
  head_sha: string | null;
  pr_number: number | null;
  base_branch: string | null;
  checks_summary: string | null;
  review_verdict: string | null;
  blocking_findings: number;
  failed_checks: string[];
  created_at: string;
  resolved: boolean;
  resolution: { option_id: string; option_label: string; selected_by: string; selected_at: string } | null;
  approval_binding: {
    pr_number: number;
    approved_head_sha: string;
    base_branch: string;
    approved_by: string;
    approved_at: string;
  } | null;
}

/** Unified decision displayed in the Decision Inbox (from either core decisions or live flow questions). */
export interface InboxDecision {
  id: string;
  source: "decision" | "question";
  sessionId: string;
  repo: string;
  ticketNumber: number;
  kind: DecisionKind;
  stage: string;
  askedBy: string;
  prompt: string;
  summary: string;
  options: DecisionOption[];
  allowFreeText: boolean;
  headSha?: string;
  prNumber?: number;
  checksSummary?: string;
  reviewVerdict?: string;
  createdAt: string;
  resolved: boolean;
  resolution?: string;
  resolvedBy?: string;
}

export interface WorktreeInfo {
  name: string;
  path: string;
  branch: string;
  is_main: string;
  dirty?: string;
}

export interface WorkspaceRecord {
  id: string;
  slug: string;
  owner: string;
  name: string;
  path: string;
  default_branch: string;
  current_branch: string;
  project_number: number | null;
  auto_discovered: boolean;
  last_seen_at: string;
  worktrees?: WorktreeInfo[];
}

export interface GithubTicketSummary {
  number: number;
  repo: string;
  title: string;
  body: string;
  state: string;
  issue_type: string;
  labels: string[];
  assignees: string[];
  author: string;
  comments: number;
  url: string;
  updated_at: string;
  project_fields: Record<string, string>;
  tier: string;
}

export interface GithubViewerSummary {
  connected: boolean;
  login: string;
  name: string;
  orgs: string[];
  token_source: string;
  error: string;
}

export interface StageNodeData {
  id: string;
  label: string;
  status: StageStatus;
  durationSec: number;
  currentStep: string;
  role: string;
  tokensIn?: number;
  tokensOut?: number;
  dependsOn: string[];
}

export interface TimelineSpanData {
  id: string;
  stage: string;
  label: string;
  status: string;
  start_sec: number;
  duration_sec: number;
  note: string;
}

export interface TimelineLaneData {
  session_id: string;
  repo: string;
  ticket_number: number;
  ticket_title: string;
  kind: string;
  status: string;
  total_sec: number;
  spans: TimelineSpanData[];
}

export interface UsageRowData {
  key: string;
  session_id: string;
  repo: string;
  ticket_number: number;
  stage: string;
  role: string;
  status: string;
  duration_sec: number;
  tokens_in: number | null;
  tokens_out: number | null;
}

export interface TelemetrySummary {
  timeline_lanes: TimelineLaneData[];
  usage_rows: UsageRowData[];
  totals: {
    elapsed_sec: number;
    tokens_in: number;
    tokens_out: number;
  };
}

export interface DiffLineData {
  old_line: number | null;
  new_line: number | null;
  kind: "context" | "add" | "del";
  text: string;
}

export interface DiffFileData {
  file: string;
  lines: DiffLineData[];
}

export interface ReviewCommentData {
  id: string;
  file: string;
  line: number;
  author: string;
  body: string;
  routed_to_implementer: boolean;
  created_at?: string;
}

export interface ReviewFindingData {
  id: string;
  severity: "blocking" | "non-blocking";
  file: string;
  line: number;
  scenario: string;
  trigger: string;
  explanation: string;
  suggested_fix: string;
  status: string;
}

export interface SessionDiffResponse {
  session_id: string;
  source: string;
  files: DiffFileData[];
  comments: ReviewCommentData[];
  findings: ReviewFindingData[];
}

export interface HistoricalRunSummary {
  run_id: string;
  flow: string;
  repo: string;
  workspace_path: string;
  subject: string;
  state: string;
  event_count: number;
  file_path: string;
  modified_at: string;
}

export interface LaunchSessionPayload {
  kind: SessionKind;
  repo: string;
  ticket_number: number;
  ticket_title?: string;
  issue_type?: string;
  auto?: boolean;
  simulation?: boolean;
}

export interface GithubRepoSummary {
  id: number;
  slug: string;
  owner: string;
  name: string;
  description: string;
  private: boolean;
  default_branch: string;
  open_issues_count: number;
  html_url: string;
  updated_at: string;
}

export interface GithubIssueRef {
  repo: string;
  number: number;
  title: string;
  state: string;
  issue_type: string;
}

export interface GithubTicketRelationNode {
  id: string;
  repo: string;
  number: number;
  title: string;
  body: string;
  state: string;
  issue_type: string;
  tier: string;
  labels: string[];
  assignees: string[];
  author: string;
  comments: number;
  url: string;
  updated_at: string;
  project_fields: Record<string, string>;
  parent: GithubIssueRef | null;
  sub_issues: GithubIssueRef[];
  blocked_by: GithubIssueRef[];
  blocking: GithubIssueRef[];
}

export interface GithubTreeBranch {
  id: string;
  ticket: GithubTicketRelationNode;
  open_blocker_count: number;
  children_total: number;
  children_done: number;
  children: GithubTreeBranch[];
}

export interface GithubTreeEdge {
  id: string;
  source: string;
  target: string;
  kind: "parent" | "blocks";
}

export interface GithubTicketTreeResponse {
  mode: "hierarchy" | "dependencies";
  repos: string[];
  nodes: GithubTicketRelationNode[];
  roots: GithubTreeBranch[];
  edges: GithubTreeEdge[];
  stats: {
    total: number;
    open: number;
    blocked: number;
    roots: number;
    edges: number;
  };
}
