"""Pydantic models for the Fugue Web Command Center API and persistence layer."""

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class SessionKind(StrEnum):
    """The workflow kind launched in a web session."""

    LOGIC = "logic"  # M-ticket analysis (Feature, Bug, Maintenance)
    UNIT = "unit"  # S/XS unit work (Task, Test, Documentation)
    RUN = "run"  # Full M batch run end-to-end
    QUESTION = "question"  # Interactive L/Question interview
    DELIVERY = "delivery"  # Pull request merge & close delivery


class SessionStatus(StrEnum):
    """Lifecycle state of a managed session."""

    QUEUED = "queued"
    RUNNING = "running"
    WAITING = "waiting"  # waiting for user answer / decision
    HELD = "held"  # a work agent is held for steering
    STOPPED = "stopped"
    FINISHED = "finished"
    FAILED = "failed"


class WorkspaceRecord(BaseModel):
    """A registered local Git checkout linked to a GitHub repository."""

    model_config = ConfigDict(frozen=True)

    id: str
    slug: str  # owner/repo
    owner: str
    name: str
    path: str
    default_branch: str = "develop"
    current_branch: str = ""
    project_number: int | None = None
    auto_discovered: bool = True
    last_seen_at: str


class RegisterWorkspaceRequest(BaseModel):
    path: str = Field(min_length=1)
    project_number: int | None = None


class ScanWorkspacesRequest(BaseModel):
    roots: list[str] = Field(default_factory=list)


class GithubRepoSummary(BaseModel):
    """A GitHub repository accessible to the authenticated user."""

    id: int
    slug: str
    owner: str
    name: str
    description: str = ""
    private: bool = False
    default_branch: str = "main"
    open_issues_count: int = 0
    html_url: str = ""
    updated_at: str = ""
    local_workspace: WorkspaceRecord | None = None


class GithubProjectFieldSummary(BaseModel):
    id: str
    name: str
    data_type: str
    options: list[str] = Field(default_factory=list)


class GithubProjectSummary(BaseModel):
    """A GitHub Project v2 belonging to the user or any of their organizations."""

    id: str
    number: int
    title: str
    owner: str
    owner_type: Literal["user", "organization"]
    short_description: str = ""
    closed: bool = False
    url: str = ""
    item_count: int = 0
    fields: list[GithubProjectFieldSummary] = Field(default_factory=list)


class GithubTicketSummary(BaseModel):
    """Unified ticket view from a GitHub repo or Project v2 board."""

    number: int
    repo: str  # owner/repo
    title: str
    body: str = ""
    state: str = "open"
    issue_type: str = ""
    labels: list[str] = Field(default_factory=list)
    assignees: list[str] = Field(default_factory=list)
    author: str = ""
    comments: int = 0
    url: str = ""
    updated_at: str = ""
    project_fields: dict[str, str] = Field(default_factory=dict)
    tier: str = ""  # epic | question | logic | unit | ""


class GithubIssueRef(BaseModel):
    """Lightweight reference to a related GitHub issue (parent, sub-issue, blocker, or blocked)."""

    repo: str
    number: int
    title: str = ""
    state: str = "open"
    issue_type: str = ""


class GithubTicketRelationNode(BaseModel):
    """GitHub work item enriched with native parent, sub-issue, and dependency relationships."""

    id: str  # owner/repo#number
    repo: str
    number: int
    title: str
    body: str = ""
    state: str = "open"
    issue_type: str = ""
    tier: str = ""
    labels: list[str] = Field(default_factory=list)
    assignees: list[str] = Field(default_factory=list)
    author: str = ""
    comments: int = 0
    url: str = ""
    updated_at: str = ""
    project_fields: dict[str, str] = Field(default_factory=dict)
    parent: GithubIssueRef | None = None
    sub_issues: list[GithubIssueRef] = Field(default_factory=list)
    blocked_by: list[GithubIssueRef] = Field(default_factory=list)
    blocking: list[GithubIssueRef] = Field(default_factory=list)


class GithubPullSummary(BaseModel):
    number: int
    repo: str
    title: str
    state: str
    draft: bool = False
    head: str = ""
    base: str = ""
    sha: str = ""
    author: str = ""
    url: str = ""
    updated_at: str = ""


class GithubViewerSummary(BaseModel):
    connected: bool
    login: str = ""
    name: str = ""
    avatar_url: str = ""
    orgs: list[str] = Field(default_factory=list)
    token_source: str = "none"
    error: str = ""


class StepProgress(BaseModel):
    name: str
    status: Literal["pending", "running", "done", "failed"] = "pending"
    detail: str = ""
    parts: list[dict[str, Any]] = Field(default_factory=list)


class PendingQuestionRecord(BaseModel):
    """A serialized `fugue.core.reporting.questions.Question` awaiting a browser answer."""

    question_id: str
    session_id: str
    thread: str = ""  # empty for flow-level question, agent name for thread question
    kind: Literal["ask", "select", "chat", "form"]
    text: str
    body: str = ""
    tags: list[str] = Field(default_factory=list)
    asked_by: str = ""
    options: list[str] = Field(default_factory=list)
    default: str = ""
    selected: list[str] = Field(default_factory=list)
    other: str | None = None
    placeholder: str = ""
    fields: list[dict[str, Any]] = Field(default_factory=list)
    submit: str = "Submit"
    created_at: str
    resolved: bool = False
    answer_payload: dict[str, Any] | None = None


class SessionSummary(BaseModel):
    """Live & persisted state of a single Fugue session."""

    id: str
    kind: SessionKind
    repo: str  # owner/repo
    workspace_path: str = ""
    ticket_number: int
    ticket_title: str = ""
    issue_type: str = ""
    flow_name: str
    status: SessionStatus
    step: str = ""
    position: int = 0
    total_steps: int = 0
    steps: list[StepProgress] = Field(default_factory=list)
    active_agents: list[str] = Field(default_factory=list)
    held_agents: list[str] = Field(default_factory=list)
    agents_with_logs: list[str] = Field(default_factory=list)
    worktree_path: str = ""
    branch: str = ""
    pull_request: int | None = None
    pending_questions: int = 0
    auto: bool = False
    simulation: bool = False
    provider_override: str | None = None
    launched_by: str = "developer"
    error: str = ""
    created_at: str
    updated_at: str


class SessionEventRecord(BaseModel):
    seq: int
    session_id: str
    kind: str
    payload: dict[str, Any]
    created_at: str


class LaunchSessionRequest(BaseModel):
    kind: SessionKind
    repo: str  # owner/repo
    ticket_number: int = Field(gt=0)
    ticket_title: str = ""
    issue_type: str = ""
    workspace_path: str | None = None
    project_number: int | None = None
    auto: bool = False
    batch_size: int | None = None
    base_branch: str | None = None
    provider_override: Literal["claude", "codex"] | None = None
    simulation: bool = False
    launched_by: str = "developer"


class LaunchBatchAnalysisRequest(BaseModel):
    repo: str
    ticket_numbers: list[int] = Field(min_length=1)
    workspace_path: str | None = None
    project_number: int | None = None
    auto: bool = False
    simulation: bool = False


class AnswerQuestionRequest(BaseModel):
    values: list[str] = Field(default_factory=list)
    other: bool = False
    answers: list[dict[str, Any]] = Field(default_factory=list)
    typed_message: bool = False


class SendThreadMessageRequest(BaseModel):
    thread: str = "conversation"
    text: str = Field(min_length=1)
    question_id: str | None = None


class ThreadControlRequest(BaseModel):
    thread: str = "conversation"
    action: Literal["interrupt", "resume", "end"]


class OrchestratorToolCall(BaseModel):
    title: str
    input: str
    result: str | None = None


class OrchestratorMessageRecord(BaseModel):
    id: str
    role: Literal["user", "assistant", "system", "tool"]
    content: str
    tool: OrchestratorToolCall | None = None
    created_at: str


class OrchestratorSendRequest(BaseModel):
    text: str = Field(min_length=1)
    mode: Literal["auto", "agent", "local"] | None = None


class UiPreferences(BaseModel):
    """Single-user configurable HUD, Orchestrator, and workflow preferences for Bojan Ivanovski."""

    operator_name: str = "Bojan"
    hud_theme: Literal[
        "bojan-obsidian",
        "bojan-daylight",
        "jarvis-cyan",
        "arc-amber",
        "stealth-emerald",
        "crimson-ops",
        "ghost-mono",
    ] = "bojan-obsidian"
    accent_color: str = "#69c9e7"
    grid_intensity: float = Field(default=0.45, ge=0.0, le=1.0)
    scanline_overlay: bool = True
    glass_blur: int = Field(default=14, ge=0, le=30)
    density: Literal["compact", "comfortable", "spacious"] = "comfortable"
    sound_cues: bool = True
    auto_speak: bool = True
    speak_greeting_on_boot: bool = True
    speak_event_alerts: bool = True
    voice_rate: float = Field(default=1.04, ge=0.6, le=1.6)
    voice_pitch: float = Field(default=0.95, ge=0.5, le=1.5)
    voice_name: str = "bm_george"
    pulse_alerts: bool = True
    auto_focus_decisions: bool = True
    default_simulation_mode: bool = False
    default_auto_approve: bool = False
    mcp_writes_paused: bool = False
    default_batch_size: int = Field(default=4, ge=1, le=20)
    max_concurrent_sessions: int = Field(default=8, ge=1, le=32)
    orchestrator_mode: Literal["auto", "agent", "local"] = "auto"
    orchestrator_provider: Literal["claude", "codex"] = "claude"
    orchestrator_system_prompt: str = (
        "You are FUGUE, Bojan Ivanovski's personal JARVIS-grade engineering orchestrator across "
        "all of his GitHub repositories, Projects v2, tickets, worktrees, and live coding agents. "
        "Match Bojan's practical systems mindset (Software / Systems / Exploration): "
        "evidence-first, architecture-aware, crisp Markdown, strict guardrails, "
        "human-in-the-loop decisions, and zero filler."
    )
    workspace_scan_roots: list[str] = Field(default_factory=lambda: ["/home/admin/Coding"])
    github_default_owner: str = "Bojan-Ivanovski"
    pinned_repos: list[str] = Field(default_factory=lambda: ["Folt-CLI/fugue"])
    pinned_projects: list[str] = Field(default_factory=list)


class SettingItem(BaseModel):
    key: str
    value: Any
    shown: str
    source: str
    local_only: bool = False
    secret: bool = False


class UpdateSettingRequest(BaseModel):
    key: str
    value: str | None = None  # None means unset
    scope: Literal["global", "local", "private"] = "local"
    workspace_path: str | None = None


class HistoricalRunSummary(BaseModel):
    run_id: str
    flow: str
    repo: str
    workspace_path: str
    subject: str
    state: str
    event_count: int
    file_path: str
    modified_at: str


class TicketCommentRequest(BaseModel):
    body: str = Field(min_length=1)


class TicketUpdateRequest(BaseModel):
    state: Literal["open", "closed"] | None = None
    title: str | None = None
    body: str | None = None


class StreamEventRecord(BaseModel):
    """Persisted, monotonically sequence-numbered SSE event log entry."""

    seq: int
    channel: str
    event_type: str
    payload: dict[str, Any]
    created_at: str


class ResolveDecisionRequest(BaseModel):
    """Payload forwarded directly to `fugue.core.decisions.resolve_decision`."""

    choice: str = Field(min_length=1)
    expected_head_sha: str | None = None
    actor: str = "developer"


class VerifyMergeApprovalRequest(BaseModel):
    """Payload forwarded directly to `fugue.core.decisions.verify_merge_approval`."""

    current_head_sha: str = Field(min_length=7)
    current_base_branch: str = "develop"
    pr_state: str = "open"
    labels: list[str] | None = None


def utc_now_iso() -> str:
    """ISO-8601 UTC timestamp string."""
    return datetime.now().astimezone().isoformat()
