/**
 * Phase 1 Mock Dataset — uses GLOSSARY.md terminology strictly:
 * work item, Size (XS/S/M/L), Status (S0..S5), stage (load, validate, analyse,
 * select, prepare, implement, verify, deliver, monitor, review, repair, merge, close),
 * role (analyst, implementer, reviewer, conversation agent), approval (bound to head SHA),
 * blocking finding / non-blocking finding, scenario, usage record (time + tokens only).
 */

export type StageName =
  | "load"
  | "validate"
  | "analyse"
  | "select"
  | "prepare"
  | "implement"
  | "verify"
  | "deliver"
  | "monitor"
  | "review"
  | "repair"
  | "merge"
  | "close";

export type StageStatus = "pending" | "running" | "waiting" | "done" | "failed";
export type RunOverallStatus = "running" | "waiting" | "failed" | "done" | "stopped";
export type TicketSize = "XS" | "S" | "M" | "L";
export type TicketStatus =
  | "S0: To Do"
  | "S1: In Analysis"
  | "S3: Ready For Implementation"
  | "S4: In Implementation"
  | "S5: Done";

export type DecisionKind =
  | "question"
  | "solution_selection"
  | "merge_approval"
  | "permission";

export interface StageNodeData {
  id: StageName;
  label: string;
  status: StageStatus;
  durationSec: number;
  currentStep: string;
  role?: "analyst" | "implementer" | "reviewer" | "conversation agent" | "engine";
  tokensIn?: number;
  tokensOut?: number;
  dependsOn: StageName[];
}

export interface DecisionItem {
  id: string;
  runId: string;
  repo: string;
  ticketNumber: number;
  ticketTitle: string;
  kind: DecisionKind;
  stage: StageName;
  askedBy: string;
  prompt: string;
  summary: string;
  options: Array<{ id: string; label: string; detail?: string; recommended?: boolean }>;
  /** For merge_approval only: exact head commit SHA that this approval binds to. */
  headSha?: string;
  prNumber?: number;
  checksSummary?: string;
  reviewVerdict?: string;
  createdAt: string;
  resolved: boolean;
  resolution?: string;
}

export interface BackgroundAgentTask {
  id: string;
  runId: string;
  repo: string;
  ticketNumber: number;
  role: "analyst" | "implementer" | "reviewer" | "conversation agent";
  stage: StageName;
  currentStep: string;
  status: "running" | "waiting" | "failed";
  startedOffsetSec: number;
}

export interface TimelineSpan {
  id: string;
  stage: StageName;
  label: string;
  status: "running" | "waiting" | "done" | "failed";
  startMin: number;
  durationMin: number;
  note?: string;
}

export interface ReviewFinding {
  id: string;
  severity: "blocking" | "non-blocking";
  file: string;
  line: number;
  scenario: string;
  trigger: string;
  explanation: string;
  suggestedFix: string;
  status: "open" | "sent_to_implementer" | "resolved";
}

export interface DiffHunkLine {
  oldLine: number | null;
  newLine: number | null;
  kind: "context" | "add" | "del";
  text: string;
}

export interface InlineComment {
  id: string;
  file: string;
  line: number;
  author: "developer" | "reviewer";
  body: string;
  routedToImplementer: boolean;
  createdAt: string;
}

export interface TranscriptToolCall {
  id: string;
  tool: string;
  summary: string;
  input: string;
  output: string;
  durationMs: number;
}

export interface SessionTranscript {
  id: string;
  role: "analyst" | "implementer" | "reviewer";
  stage: StageName;
  finalResultTitle: string;
  finalResultMarkdown: string;
  toolCalls: TranscriptToolCall[];
  tokensIn: number;
  tokensOut: number;
  elapsedSec: number;
}

export interface MockRun {
  id: string;
  repo: string;
  ticketNumber: number;
  ticketTitle: string;
  issueType: "Feature" | "Bug" | "Task" | "Question" | "Test";
  size: TicketSize;
  ticketStatus: TicketStatus;
  overallStatus: RunOverallStatus;
  branch: string;
  worktree: string;
  pullRequest?: number;
  headSha?: string;
  stages: StageNodeData[];
  timeline: TimelineSpan[];
  findings: ReviewFinding[];
  diffFile: string;
  diffLines: DiffHunkLine[];
  inlineComments: InlineComment[];
  transcripts: SessionTranscript[];
}

export const INITIAL_RUNS: MockRun[] = [
  {
    id: "run-402",
    repo: "Folt-CLI/fugue",
    ticketNumber: 402,
    ticketTitle: "Run an M's units end-to-end in batches",
    issueType: "Feature",
    size: "M",
    ticketStatus: "S4: In Implementation",
    overallStatus: "waiting",
    branch: "feature/402-batch-units",
    worktree: ".worktrees/feature/402-batch-units",
    pullRequest: 421,
    headSha: "9eb5e20f4a1c",
    stages: [
      { id: "load", label: "Load", status: "done", durationSec: 3, currentStep: "Fetched ticket & 4 children", role: "engine", dependsOn: [] },
      { id: "validate", label: "Validate", status: "done", durationSec: 2, currentStep: "Ready to start (S3)", role: "engine", dependsOn: ["load"] },
      { id: "prepare", label: "Prepare", status: "done", durationSec: 9, currentStep: "Worktree ready on develop", role: "engine", dependsOn: ["validate"] },
      { id: "implement", label: "Implement", status: "done", durationSec: 214, currentStep: "Batch 1 (3 units) committed", role: "implementer", tokensIn: 48200, tokensOut: 11400, dependsOn: ["prepare"] },
      { id: "verify", label: "Verify", status: "done", durationSec: 38, currentStep: "ruff, mypy, pytest, build green", role: "engine", dependsOn: ["implement"] },
      { id: "deliver", label: "Deliver", status: "done", durationSec: 7, currentStep: "Updated PR #421 @ 9eb5e20", role: "engine", dependsOn: ["verify"] },
      { id: "monitor", label: "Monitor", status: "done", durationSec: 64, currentStep: "CI checks passed (4/4)", role: "engine", dependsOn: ["deliver"] },
      { id: "review", label: "Review", status: "done", durationSec: 89, currentStep: "Clean read-only review", role: "reviewer", tokensIn: 31800, tokensOut: 4200, dependsOn: ["monitor"] },
      { id: "merge", label: "Merge", status: "waiting", durationSec: 185, currentStep: "Waiting for head SHA approval", role: "engine", dependsOn: ["review"] },
      { id: "close", label: "Close", status: "pending", durationSec: 0, currentStep: "Set Disposition: Merged", role: "engine", dependsOn: ["merge"] },
    ],
    timeline: [
      { id: "t1", stage: "prepare", label: "load → prepare", status: "done", startMin: 0, durationMin: 1.2 },
      { id: "t2", stage: "implement", label: "implement (batch 1)", status: "done", startMin: 1.2, durationMin: 3.6 },
      { id: "t3", stage: "verify", label: "verify + CI", status: "done", startMin: 4.8, durationMin: 1.8 },
      { id: "t4", stage: "review", label: "read-only review", status: "done", startMin: 6.6, durationMin: 1.5 },
      { id: "t5", stage: "merge", label: "waiting: merge approval (9eb5e20)", status: "waiting", startMin: 8.1, durationMin: 3.9, note: "Bound to head SHA 9eb5e20f4a1c" },
    ],
    findings: [
      {
        id: "f-402-1",
        severity: "non-blocking",
        file: "src/fugue/core/work/batch/pick.py",
        line: 44,
        scenario: "Scenario 3 — Re-picking after partial batch interruption",
        trigger: "Batch size set above remaining eligible units",
        explanation: "Slice bounds safely clamp, though logging the clamped batch size would aid audit replay.",
        suggestedFix: "Emit a Message event when remaining units are fewer than work.batch_size.",
        status: "open",
      },
    ],
    diffFile: "src/fugue/core/work/batch/pick.py",
    diffLines: [
      { oldLine: 39, newLine: 39, kind: "context", text: "def pick_batch(units: Sequence[Ticket], limit: int) -> list[Ticket]:" },
      { oldLine: 40, newLine: 40, kind: "context", text: "    eligible = [u for u in units if is_ready_to_start(u)]" },
      { oldLine: 41, newLine: null, kind: "del", text: "    return eligible[:limit]" },
      { oldLine: null, newLine: 41, kind: "add", text: "    ordered = sorted(eligible, key=lambda t: t.number)" },
      { oldLine: null, newLine: 42, kind: "add", text: "    chosen = ordered[:limit]" },
      { oldLine: null, newLine: 43, kind: "add", text: "    return chosen" },
    ],
    inlineComments: [],
    transcripts: [
      {
        id: "tr-402-rev",
        role: "reviewer",
        stage: "review",
        finalResultTitle: "Read-only review clean — 0 blocking findings, 1 non-blocking note",
        finalResultMarkdown:
          "Verified PR #421 at head `9eb5e20f4a1c` against all 4 in-scope scenarios. Batch picking respects `blocked_by` prerequisites, worktree locking prevents concurrent writes, and verification gates pass.",
        tokensIn: 31800,
        tokensOut: 4200,
        elapsedSec: 89,
        toolCalls: [
          { id: "tc-1", tool: "git_diff", summary: "Read diff develop...9eb5e20f4a1c (6 files)", input: "base=develop head=9eb5e20f4a1c", output: "+248 -39 across 6 files", durationMs: 140 },
          { id: "tc-2", tool: "read_file", summary: "Inspect src/fugue/core/work/batch/pick.py", input: "path=src/fugue/core/work/batch/pick.py", output: "88 lines read", durationMs: 22 },
          { id: "tc-3", tool: "read_checks", summary: "Verify CI check runs for 9eb5e20f4a1c", input: "pr=421", output: "ruff, mypy, pytest, build: all conclusion=success", durationMs: 310 },
        ],
      },
      {
        id: "tr-402-imp",
        role: "implementer",
        stage: "implement",
        finalResultTitle: "Implemented batch picker, runner loop, and 14 unit tests",
        finalResultMarkdown:
          "Completed batch execution for units #403, #404, and #405 inside `.worktrees/feature/402-batch-units`. All configured verification checks passed before delivery.",
        tokensIn: 48200,
        tokensOut: 11400,
        elapsedSec: 214,
        toolCalls: [
          { id: "tc-4", tool: "edit_file", summary: "Update batch/pick.py deterministic ordering", input: "path=src/fugue/core/work/batch/pick.py", output: "Applied 1 edit", durationMs: 18 },
          { id: "tc-5", tool: "run_checks", summary: "Run ruff, mypy, pytest, uv build", input: "cwd=.worktrees/feature/402-batch-units", output: "678 passed, 0 mypy errors", durationMs: 19400 },
        ],
      },
    ],
  },
  {
    id: "run-417",
    repo: "Folt-CLI/fugue",
    ticketNumber: 417,
    ticketTitle: "Add SSE event log resume with Last-Event-ID",
    issueType: "Task",
    size: "S",
    ticketStatus: "S4: In Implementation",
    overallStatus: "running",
    branch: "task/417-sse-event-log",
    worktree: ".worktrees/task/417-sse-event-log",
    pullRequest: 424,
    headSha: "292bcee8d10a",
    stages: [
      { id: "load", label: "Load", status: "done", durationSec: 2, currentStep: "Ticket & scope loaded", role: "engine", dependsOn: [] },
      { id: "validate", label: "Validate", status: "done", durationSec: 1, currentStep: "Size S, 0 blockers", role: "engine", dependsOn: ["load"] },
      { id: "prepare", label: "Prepare", status: "done", durationSec: 8, currentStep: "Worktree created", role: "engine", dependsOn: ["validate"] },
      { id: "implement", label: "Implement", status: "done", durationSec: 162, currentStep: "SSE stream & cursor query", role: "implementer", tokensIn: 36900, tokensOut: 8900, dependsOn: ["prepare"] },
      { id: "verify", label: "Verify", status: "done", durationSec: 29, currentStep: "All local gates green", role: "engine", dependsOn: ["implement"] },
      { id: "deliver", label: "Deliver", status: "done", durationSec: 6, currentStep: "PR #424 opened", role: "engine", dependsOn: ["verify"] },
      { id: "review", label: "Review", status: "failed", durationSec: 74, currentStep: "1 blocking finding raised", role: "reviewer", tokensIn: 24100, tokensOut: 3600, dependsOn: ["deliver"] },
      { id: "repair", label: "Repair", status: "running", durationSec: 47, currentStep: "Fixing Last-Event-ID gap race", role: "implementer", tokensIn: 14500, tokensOut: 2900, dependsOn: ["review"] },
      { id: "merge", label: "Merge", status: "pending", durationSec: 0, currentStep: "Awaiting clean re-review", role: "engine", dependsOn: ["repair"] },
    ],
    timeline: [
      { id: "t417-1", stage: "prepare", label: "prepare", status: "done", startMin: 0.4, durationMin: 0.8 },
      { id: "t417-2", stage: "implement", label: "implement", status: "done", startMin: 1.2, durationMin: 2.7 },
      { id: "t417-3", stage: "verify", label: "verify", status: "done", startMin: 3.9, durationMin: 0.7 },
      { id: "t417-4", stage: "review", label: "review: 1 blocking", status: "failed", startMin: 4.6, durationMin: 1.4, note: "Blocking finding in sse.py:82" },
      { id: "t417-5", stage: "repair", label: "repair (running)", status: "running", startMin: 6.0, durationMin: 2.8 },
    ],
    findings: [
      {
        id: "f-417-1",
        severity: "blocking",
        file: "src/backend/sse.py",
        line: 82,
        scenario: "Scenario 2 — Client reconnects mid-burst with Last-Event-ID",
        trigger: "Event published between SQLite cursor read and queue subscription",
        explanation:
          "Subscribing to the live queue after querying `seq > last_event_id` can drop events emitted in the gap, causing missed stage transitions.",
        suggestedFix:
          "Subscribe to the channel before querying SQLite, then deduplicate queued items by `seq <= last_replayed_seq`.",
        status: "sent_to_implementer",
      },
      {
        id: "f-417-2",
        severity: "non-blocking",
        file: "src/backend/sse.py",
        line: 109,
        scenario: "Scenario 4 — Idle stream keepalive",
        trigger: "Reverse proxy idle timeout under 30s",
        explanation: "Heartbeat comment interval is 25s; making it configurable via settings is helpful.",
        suggestedFix: "Expose `heartbeat_seconds` on `StreamConfig`.",
        status: "open",
      },
    ],
    diffFile: "src/backend/sse.py",
    diffLines: [
      { oldLine: 78, newLine: 78, kind: "context", text: "async def stream_events(store: WebStore, bus: EventBus, last_id: int):" },
      { oldLine: 79, newLine: null, kind: "del", text: "    backlog = await store.list_events(after_seq=last_id)" },
      { oldLine: 80, newLine: null, kind: "del", text: "    for ev in backlog: yield format_sse(ev)" },
      { oldLine: 81, newLine: null, kind: "del", text: "    async with bus.subscribe(channel) as queue:" },
      { oldLine: null, newLine: 79, kind: "add", text: "    async with bus.subscribe(channel) as queue:" },
      { oldLine: null, newLine: 80, kind: "add", text: "        backlog = await store.list_events(after_seq=last_id)" },
      { oldLine: null, newLine: 81, kind: "add", text: "        seen_seq = last_id" },
      { oldLine: null, newLine: 82, kind: "add", text: "        for ev in backlog:" },
      { oldLine: null, newLine: 83, kind: "add", text: "            seen_seq = max(seen_seq, ev.seq)" },
      { oldLine: null, newLine: 84, kind: "add", text: "            yield format_sse(ev)" },
    ],
    inlineComments: [
      {
        id: "ic-1",
        file: "src/backend/sse.py",
        line: 82,
        author: "reviewer",
        body: "Blocking: subscribe before querying backlog so burst events between DB read and subscribe are never lost.",
        routedToImplementer: true,
        createdAt: "00:48",
      },
    ],
    transcripts: [
      {
        id: "tr-417-rep",
        role: "implementer",
        stage: "repair",
        finalResultTitle: "In progress — reordering subscribe-before-replay and adding race regression test",
        finalResultMarkdown:
          "Subscribed to `EventBus` prior to reading SQLite backlog and added `seen_seq` deduplication. Currently running `pytest tests/test_sse.py` to verify burst reconnect scenario.",
        tokensIn: 14500,
        tokensOut: 2900,
        elapsedSec: 47,
        toolCalls: [
          { id: "tc-417-1", tool: "edit_file", summary: "Fix subscribe-before-replay ordering in src/backend/sse.py", input: "path=src/backend/sse.py", output: "Applied 1 edit (+6/-3)", durationMs: 14 },
          { id: "tc-417-2", tool: "run_command", summary: "Run pytest tests/test_sse.py", input: "uv run pytest tests/test_sse.py", output: "Running…", durationMs: 1200 },
        ],
      },
    ],
  },
  {
    id: "run-425",
    repo: "Folt-CLI/fugue",
    ticketNumber: 425,
    ticketTitle: "Move readiness & approval binding out of web layer into fugue.core",
    issueType: "Feature",
    size: "M",
    ticketStatus: "S1: In Analysis",
    overallStatus: "waiting",
    branch: "feature/425-core-decisions",
    worktree: "",
    stages: [
      { id: "load", label: "Load", status: "done", durationSec: 2, currentStep: "Ticket #425 read", role: "engine", dependsOn: [] },
      { id: "validate", label: "Validate", status: "done", durationSec: 1, currentStep: "M analysis required", role: "engine", dependsOn: ["load"] },
      { id: "analyse", label: "Analyse", status: "done", durationSec: 132, currentStep: "2 architecture options drafted", role: "analyst", tokensIn: 54100, tokensOut: 9800, dependsOn: ["validate"] },
      { id: "select", label: "Select", status: "waiting", durationSec: 310, currentStep: "Waiting for developer selection", role: "analyst", dependsOn: ["analyse"] },
      { id: "prepare", label: "Prepare", status: "pending", durationSec: 0, currentStep: "Create branch & worktree", role: "engine", dependsOn: ["select"] },
      { id: "implement", label: "Implement", status: "pending", durationSec: 0, currentStep: "Delegate S/XS units", role: "implementer", dependsOn: ["prepare"] },
    ],
    timeline: [
      { id: "t425-1", stage: "analyse", label: "analyse (2 options)", status: "done", startMin: 1.5, durationMin: 2.2 },
      { id: "t425-2", stage: "select", label: "waiting: solution selection", status: "waiting", startMin: 3.7, durationMin: 5.2, note: "Trigger fired: significant architectural commitment" },
    ],
    findings: [],
    diffFile: "src/fugue/core/work/approval.py",
    diffLines: [
      { oldLine: 1, newLine: 1, kind: "context", text: "# No diff yet — waiting for solution selection in stage `select`." },
    ],
    inlineComments: [],
    transcripts: [
      {
        id: "tr-425-an",
        role: "analyst",
        stage: "analyse",
        finalResultTitle: "2 options ready — Option 1 recommended (pure core policy service)",
        finalResultMarkdown:
          "**Option 1 (Recommended):** Extract `ReadinessCheck` and `ApprovalRecord` into `fugue.core.policy` so CLI and web share one immutable validator.\n\n**Option 2:** Keep approval binding on `DeliveryFlow` and expose helper methods for web endpoints.",
        tokensIn: 54100,
        tokensOut: 9800,
        elapsedSec: 132,
        toolCalls: [
          { id: "tc-425-1", tool: "search_code", summary: "Locate approval & readiness guards across core/web", input: "query=ApproveMergeNode|ready_to_start", output: "7 matches in 4 files", durationMs: 38 },
          { id: "tc-425-2", tool: "read_file", summary: "Inspect src/fugue/core/work/delivery/nodes.py", input: "path=src/fugue/core/work/delivery/nodes.py", output: "210 lines read", durationMs: 19 },
        ],
      },
    ],
  },
  {
    id: "run-118",
    repo: "Bojan-Ivanovski/tixyo",
    ticketNumber: 118,
    ticketTitle: "Question: Shared local-first SQLite event schema across repositories",
    issueType: "Question",
    size: "L",
    ticketStatus: "S1: In Analysis",
    overallStatus: "waiting",
    branch: "",
    worktree: "",
    stages: [
      { id: "load", label: "Load", status: "done", durationSec: 2, currentStep: "Question #118 loaded", role: "engine", dependsOn: [] },
      { id: "analyse", label: "Interview", status: "waiting", durationSec: 240, currentStep: "Awaiting developer answer", role: "analyst", tokensIn: 19400, tokensOut: 3100, dependsOn: ["load"] },
      { id: "select", label: "Record", status: "pending", durationSec: 0, currentStep: "Write idea file & split M children", role: "analyst", dependsOn: ["analyse"] },
    ],
    timeline: [
      { id: "t118-1", stage: "load", label: "load", status: "done", startMin: 3.0, durationMin: 0.4 },
      { id: "t118-2", stage: "analyse", label: "waiting: Question #118", status: "waiting", startMin: 3.4, durationMin: 4.5 },
    ],
    findings: [],
    diffFile: "docs/idea-01.md",
    diffLines: [
      { oldLine: 1, newLine: 1, kind: "context", text: "# Question #118 — interview open, no code diff." },
    ],
    inlineComments: [],
    transcripts: [
      {
        id: "tr-118-q",
        role: "analyst",
        stage: "analyse",
        finalResultTitle: "Clarifying whether one global SQLite DB or per-repo DBs own run history",
        finalResultMarkdown:
          "Before proposing child M work items, please confirm whether cross-repository runs share one global event sequence or federate per-repository `.fugue/runs.db` files.",
        tokensIn: 19400,
        tokensOut: 3100,
        elapsedSec: 240,
        toolCalls: [
          { id: "tc-118-1", tool: "read_ticket", summary: "Read Tixyo Question #118 and 3 comments", input: "repo=Bojan-Ivanovski/tixyo number=118", output: "Loaded body + 3 comments", durationMs: 95 },
        ],
      },
    ],
  },
  {
    id: "run-54",
    repo: "Bojan-Ivanovski/fieldnotes",
    ticketNumber: 54,
    ticketTitle: "Verify keyboard roving focus on collapsible panels",
    issueType: "Test",
    size: "XS",
    ticketStatus: "S4: In Implementation",
    overallStatus: "running",
    branch: "test/54-roving-focus",
    worktree: ".worktrees/test/54-roving-focus",
    stages: [
      { id: "load", label: "Load", status: "done", durationSec: 1, currentStep: "XS unit loaded", role: "engine", dependsOn: [] },
      { id: "prepare", label: "Prepare", status: "done", durationSec: 5, currentStep: "Worktree ready", role: "engine", dependsOn: ["load"] },
      { id: "implement", label: "Implement", status: "running", durationSec: 63, currentStep: "Writing Playwright keyboard specs", role: "implementer", tokensIn: 12200, tokensOut: 3400, dependsOn: ["prepare"] },
      { id: "verify", label: "Verify", status: "pending", durationSec: 0, currentStep: "Run vitest & tsc", role: "engine", dependsOn: ["implement"] },
      { id: "deliver", label: "Deliver", status: "pending", durationSec: 0, currentStep: "Push & open PR", role: "engine", dependsOn: ["verify"] },
    ],
    timeline: [
      { id: "t54-1", stage: "prepare", label: "prepare", status: "done", startMin: 5.5, durationMin: 0.6 },
      { id: "t54-2", stage: "implement", label: "implement (running)", status: "running", startMin: 6.1, durationMin: 3.1 },
    ],
    findings: [],
    diffFile: "tests/collapsible.spec.ts",
    diffLines: [
      { oldLine: 1, newLine: 1, kind: "add", text: "test('Enter and Space toggle collapsible panel', async ({ page }) => {" },
      { oldLine: 2, newLine: 2, kind: "add", text: "  await page.keyboard.press('Space');" },
      { oldLine: 3, newLine: 3, kind: "add", text: "  await expect(panel).toBeVisible();" },
      { oldLine: 4, newLine: 4, kind: "add", text: "});" },
    ],
    inlineComments: [],
    transcripts: [
      {
        id: "tr-54-imp",
        role: "implementer",
        stage: "implement",
        finalResultTitle: "Adding keyboard navigation tests for Radix Collapsible",
        finalResultMarkdown: "Covering Enter, Space, and focus return after closing panel.",
        tokensIn: 12200,
        tokensOut: 3400,
        elapsedSec: 63,
        toolCalls: [
          { id: "tc-54-1", tool: "write_file", summary: "Create tests/collapsible.spec.ts", input: "path=tests/collapsible.spec.ts", output: "28 lines written", durationMs: 11 },
        ],
      },
    ],
  },
];

export const INITIAL_DECISIONS: DecisionItem[] = [
  {
    id: "dec-merge-402",
    runId: "run-402",
    repo: "Folt-CLI/fugue",
    ticketNumber: 402,
    ticketTitle: "Run an M's units end-to-end in batches",
    kind: "merge_approval",
    stage: "merge",
    askedBy: "delivery",
    prompt: "Approve merge of PR #421 into develop?",
    summary:
      "All 4 CI checks passed and independent read-only review reported 0 blocking findings. Approval is bound strictly to head commit SHA `9eb5e20f4a1c`; any new commit invalidates it.",
    headSha: "9eb5e20f4a1c",
    prNumber: 421,
    checksSummary: "4/4 CI checks green (ruff, mypy, pytest, build)",
    reviewVerdict: "0 blocking · 1 non-blocking",
    options: [
      { id: "approve_sha", label: "Approve merge @ 9eb5e20f4a1c", recommended: true },
      { id: "hold_pr", label: "Hold PR open" },
    ],
    createdAt: "00:51",
    resolved: false,
  },
  {
    id: "dec-select-425",
    runId: "run-425",
    repo: "Folt-CLI/fugue",
    ticketNumber: 425,
    ticketTitle: "Move readiness & approval binding out of web layer into fugue.core",
    kind: "solution_selection",
    stage: "select",
    askedBy: "analyst",
    prompt: "Select implementation architecture for M #425",
    summary:
      "Trigger fired: significant architectural commitment across CLI and web boundaries.",
    options: [
      {
        id: "opt1",
        label: "Option 1 — Shared fugue.core.policy service",
        detail: "Readiness, selection, and SHA-bound approvals live in core; web layer only displays and forwards.",
        recommended: true,
      },
      {
        id: "opt2",
        label: "Option 2 — Keep rules on DeliveryFlow & wrap in web",
        detail: "Smaller initial diff, but leaves web-side duplication for pre-delivery checks.",
      },
    ],
    createdAt: "00:46",
    resolved: false,
  },
  {
    id: "dec-question-118",
    runId: "run-118",
    repo: "Bojan-Ivanovski/tixyo",
    ticketNumber: 118,
    ticketTitle: "Question: Shared local-first SQLite event schema across repositories",
    kind: "question",
    stage: "analyse",
    askedBy: "analyst",
    prompt: "Global single SQLite event log or per-repository SQLite stores?",
    summary:
      "Determines how SSE `Last-Event-ID` sequence numbers are scoped across multiple local repositories.",
    options: [
      {
        id: "global_db",
        label: "Single global SQLite WAL store (monotonic seq across repos)",
        recommended: true,
      },
      {
        id: "per_repo_db",
        label: "Per-repo SQLite files + federated reader",
      },
    ],
    createdAt: "00:42",
    resolved: false,
  },
  {
    id: "dec-perm-54",
    runId: "run-54",
    repo: "Bojan-Ivanovski/fieldnotes",
    ticketNumber: 54,
    ticketTitle: "Verify keyboard roving focus on collapsible panels",
    kind: "permission",
    stage: "verify",
    askedBy: "implementer",
    prompt: "Run Playwright browser verification inside .worktrees/test/54-roving-focus?",
    summary: "Executes `npx playwright test tests/collapsible.spec.ts` in the isolated worktree.",
    options: [
      { id: "allow", label: "Allow command", recommended: true },
      { id: "decline", label: "Decline & pause" },
    ],
    createdAt: "00:54",
    resolved: false,
  },
];

export const INITIAL_BACKGROUND_TASKS: BackgroundAgentTask[] = [
  {
    id: "agent-417-rep",
    runId: "run-417",
    repo: "Folt-CLI/fugue",
    ticketNumber: 417,
    role: "implementer",
    stage: "repair",
    currentStep: "Fixing Last-Event-ID gap race in sse.py",
    status: "running",
    startedOffsetSec: 47,
  },
  {
    id: "agent-54-imp",
    runId: "run-54",
    repo: "Bojan-Ivanovski/fieldnotes",
    ticketNumber: 54,
    role: "implementer",
    stage: "implement",
    currentStep: "Writing Playwright keyboard specs",
    status: "running",
    startedOffsetSec: 63,
  },
  {
    id: "agent-425-an",
    runId: "run-425",
    repo: "Folt-CLI/fugue",
    ticketNumber: 425,
    role: "analyst",
    stage: "select",
    currentStep: "Waiting for developer solution selection",
    status: "waiting",
    startedOffsetSec: 310,
  },
];
