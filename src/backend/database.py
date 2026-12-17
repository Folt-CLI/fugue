"""SQLite persistence layer for the global Fugue Web Command Center."""

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

from backend.models import (
    OrchestratorMessageRecord,
    OrchestratorToolCall,
    PendingQuestionRecord,
    SessionEventRecord,
    SessionKind,
    SessionStatus,
    SessionSummary,
    StepProgress,
    StreamEventRecord,
    UiPreferences,
    WorkspaceRecord,
    utc_now_iso,
)
from fugue.core.decisions import DecisionRecord

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    default_branch TEXT NOT NULL DEFAULT 'develop',
    current_branch TEXT NOT NULL DEFAULT '',
    project_number INTEGER,
    auto_discovered INTEGER NOT NULL DEFAULT 1,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    repo TEXT NOT NULL,
    workspace_path TEXT NOT NULL DEFAULT '',
    ticket_number INTEGER NOT NULL,
    ticket_title TEXT NOT NULL DEFAULT '',
    issue_type TEXT NOT NULL DEFAULT '',
    flow_name TEXT NOT NULL,
    status TEXT NOT NULL,
    step TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL DEFAULT 0,
    total_steps INTEGER NOT NULL DEFAULT 0,
    steps_json TEXT NOT NULL DEFAULT '[]',
    active_agents_json TEXT NOT NULL DEFAULT '[]',
    held_agents_json TEXT NOT NULL DEFAULT '[]',
    agents_with_logs_json TEXT NOT NULL DEFAULT '[]',
    worktree_path TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    pull_request INTEGER,
    auto INTEGER NOT NULL DEFAULT 0,
    simulation INTEGER NOT NULL DEFAULT 0,
    provider_override TEXT,
    launched_by TEXT NOT NULL DEFAULT 'developer',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_session_events_sid ON session_events(session_id, seq);

CREATE TABLE IF NOT EXISTS pending_questions (
    question_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    thread TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0,
    answer_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_pending_questions_open ON pending_questions(resolved, session_id);

CREATE TABLE IF NOT EXISTS orchestrator_messages (
    id TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    tool_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS preferences (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stream_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_stream_events_channel_seq ON stream_events(channel, seq);

CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_decisions_open ON decisions(resolved, run_id);
"""


class WebStore:
    """Async-safe SQLite store wrapping Python's stdlib sqlite3 in WAL mode."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.expanduser().resolve()
        self._lock = asyncio.Lock()

    async def initialize(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._init_sync)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_sync(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
            if "launched_by" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN launched_by TEXT NOT NULL DEFAULT 'developer'"
                )

    # ----- workspaces -----

    async def upsert_workspace(self, workspace: WorkspaceRecord) -> WorkspaceRecord:
        async with self._lock:
            await asyncio.to_thread(self._upsert_workspace_sync, workspace)
        return workspace

    def _upsert_workspace_sync(self, w: WorkspaceRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO workspaces (
                    id, slug, owner, name, path, default_branch, current_branch,
                    project_number, auto_discovered, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    path=excluded.path,
                    default_branch=excluded.default_branch,
                    current_branch=excluded.current_branch,
                    project_number=COALESCE(excluded.project_number, workspaces.project_number),
                    auto_discovered=excluded.auto_discovered,
                    last_seen_at=excluded.last_seen_at
                """,
                (
                    w.id,
                    w.slug,
                    w.owner,
                    w.name,
                    w.path,
                    w.default_branch,
                    w.current_branch,
                    w.project_number,
                    1 if w.auto_discovered else 0,
                    w.last_seen_at,
                ),
            )

    async def list_workspaces(self) -> list[WorkspaceRecord]:
        async with self._lock:
            return await asyncio.to_thread(self._list_workspaces_sync)

    def _list_workspaces_sync(self) -> list[WorkspaceRecord]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM workspaces ORDER BY slug ASC").fetchall()
        return [self._row_to_workspace(row) for row in rows]

    async def get_workspace_by_slug(self, slug: str) -> WorkspaceRecord | None:
        async with self._lock:
            return await asyncio.to_thread(self._get_workspace_by_slug_sync, slug)

    def _get_workspace_by_slug_sync(self, slug: str) -> WorkspaceRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM workspaces WHERE lower(slug) = lower(?)", (slug,)
            ).fetchone()
        return self._row_to_workspace(row) if row is not None else None

    async def delete_workspace(self, slug: str) -> bool:
        async with self._lock:
            return await asyncio.to_thread(self._delete_workspace_sync, slug)

    def _delete_workspace_sync(self, slug: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM workspaces WHERE lower(slug) = lower(?)", (slug,))
            return cur.rowcount > 0

    @staticmethod
    def _row_to_workspace(row: sqlite3.Row) -> WorkspaceRecord:
        return WorkspaceRecord(
            id=str(row["id"]),
            slug=str(row["slug"]),
            owner=str(row["owner"]),
            name=str(row["name"]),
            path=str(row["path"]),
            default_branch=str(row["default_branch"]),
            current_branch=str(row["current_branch"]),
            project_number=row["project_number"],
            auto_discovered=bool(row["auto_discovered"]),
            last_seen_at=str(row["last_seen_at"]),
        )

    # ----- sessions -----

    async def save_session(self, session: SessionSummary) -> None:
        async with self._lock:
            await asyncio.to_thread(self._save_session_sync, session)

    def _save_session_sync(self, s: SessionSummary) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions (
                    id, kind, repo, workspace_path, ticket_number, ticket_title, issue_type,
                    flow_name, status, step, position, total_steps, steps_json,
                    active_agents_json, held_agents_json, agents_with_logs_json,
                    worktree_path, branch, pull_request, auto, simulation,
                    provider_override, launched_by, error, created_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                ON CONFLICT(id) DO UPDATE SET
                    ticket_title=excluded.ticket_title,
                    issue_type=excluded.issue_type,
                    flow_name=excluded.flow_name,
                    status=excluded.status,
                    step=excluded.step,
                    position=excluded.position,
                    total_steps=excluded.total_steps,
                    steps_json=excluded.steps_json,
                    active_agents_json=excluded.active_agents_json,
                    held_agents_json=excluded.held_agents_json,
                    agents_with_logs_json=excluded.agents_with_logs_json,
                    worktree_path=excluded.worktree_path,
                    branch=excluded.branch,
                    pull_request=excluded.pull_request,
                    error=excluded.error,
                    updated_at=excluded.updated_at
                """,
                (
                    s.id,
                    s.kind.value,
                    s.repo,
                    s.workspace_path,
                    s.ticket_number,
                    s.ticket_title,
                    s.issue_type,
                    s.flow_name,
                    s.status.value,
                    s.step,
                    s.position,
                    s.total_steps,
                    json.dumps([step.model_dump() for step in s.steps]),
                    json.dumps(s.active_agents),
                    json.dumps(s.held_agents),
                    json.dumps(s.agents_with_logs),
                    s.worktree_path,
                    s.branch,
                    s.pull_request,
                    1 if s.auto else 0,
                    1 if s.simulation else 0,
                    s.provider_override,
                    s.launched_by,
                    s.error,
                    s.created_at,
                    s.updated_at,
                ),
            )

    async def list_sessions(
        self, *, kind: SessionKind | None = None, repo: str | None = None, limit: int = 100
    ) -> list[SessionSummary]:
        async with self._lock:
            return await asyncio.to_thread(self._list_sessions_sync, kind, repo, limit)

    def _list_sessions_sync(
        self, kind: SessionKind | None, repo: str | None, limit: int
    ) -> list[SessionSummary]:
        clauses: list[str] = []
        params: list[Any] = []
        if kind is not None:
            clauses.append("s.kind = ?")
            params.append(kind.value)
        if repo is not None:
            clauses.append("lower(s.repo) = lower(?)")
            params.append(repo)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        sql = f"""
            SELECT s.*,
                   (SELECT COUNT(*) FROM pending_questions q
                    WHERE q.session_id = s.id AND q.resolved = 0) AS open_questions
            FROM sessions s
            {where}
            ORDER BY s.updated_at DESC
            LIMIT ?
        """
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_session(row) for row in rows]

    async def get_session(self, session_id: str) -> SessionSummary | None:
        async with self._lock:
            return await asyncio.to_thread(self._get_session_sync, session_id)

    def _get_session_sync(self, session_id: str) -> SessionSummary | None:
        sql = """
            SELECT s.*,
                   (SELECT COUNT(*) FROM pending_questions q
                    WHERE q.session_id = s.id AND q.resolved = 0) AS open_questions
            FROM sessions s
            WHERE s.id = ?
        """
        with self._connect() as conn:
            row = conn.execute(sql, (session_id,)).fetchone()
        return self._row_to_session(row) if row is not None else None

    async def delete_session(self, session_id: str) -> bool:
        async with self._lock:
            return await asyncio.to_thread(self._delete_session_sync, session_id)

    def _delete_session_sync(self, session_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            return cur.rowcount > 0

    async def mark_orphaned_sessions_stopped(self) -> int:
        """On server startup, any session left 'running'/'waiting'/'held' from a prior process
        is marked stopped so the UI reflects reality."""
        async with self._lock:
            return await asyncio.to_thread(self._mark_orphaned_sync)

    def _mark_orphaned_sync(self) -> int:
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE sessions
                SET status = ?, error = COALESCE(NULLIF(error, ''), 'Server restarted'),
                    active_agents_json = '[]', held_agents_json = '[]', updated_at = ?
                WHERE status IN ('queued', 'running', 'waiting', 'held')
                """,
                (SessionStatus.STOPPED.value, now),
            )
            conn.execute("UPDATE pending_questions SET resolved = 1 WHERE resolved = 0")
            return cur.rowcount

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> SessionSummary:
        steps_raw = json.loads(str(row["steps_json"]))
        return SessionSummary(
            id=str(row["id"]),
            kind=SessionKind(str(row["kind"])),
            repo=str(row["repo"]),
            workspace_path=str(row["workspace_path"]),
            ticket_number=int(row["ticket_number"]),
            ticket_title=str(row["ticket_title"]),
            issue_type=str(row["issue_type"]),
            flow_name=str(row["flow_name"]),
            status=SessionStatus(str(row["status"])),
            step=str(row["step"]),
            position=int(row["position"]),
            total_steps=int(row["total_steps"]),
            steps=[StepProgress.model_validate(item) for item in steps_raw],
            active_agents=list(json.loads(str(row["active_agents_json"]))),
            held_agents=list(json.loads(str(row["held_agents_json"]))),
            agents_with_logs=list(json.loads(str(row["agents_with_logs_json"]))),
            worktree_path=str(row["worktree_path"]),
            branch=str(row["branch"]),
            pull_request=row["pull_request"],
            pending_questions=int(row["open_questions"]),
            auto=bool(row["auto"]),
            simulation=bool(row["simulation"]),
            provider_override=row["provider_override"],
            launched_by=str(row["launched_by"] or "developer"),
            error=str(row["error"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    # ----- events -----

    async def append_event(
        self, session_id: str, kind: str, payload: dict[str, Any]
    ) -> SessionEventRecord:
        async with self._lock:
            return await asyncio.to_thread(self._append_event_sync, session_id, kind, payload)

    def _append_event_sync(
        self, session_id: str, kind: str, payload: dict[str, Any]
    ) -> SessionEventRecord:
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO session_events (session_id, kind, payload_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (session_id, kind, json.dumps(payload, ensure_ascii=False), now),
            )
            seq = int(cur.lastrowid or 0)
        return SessionEventRecord(
            seq=seq, session_id=session_id, kind=kind, payload=payload, created_at=now
        )

    async def list_events(
        self, session_id: str, *, after_seq: int = 0, limit: int = 500
    ) -> list[SessionEventRecord]:
        async with self._lock:
            return await asyncio.to_thread(self._list_events_sync, session_id, after_seq, limit)

    def _list_events_sync(
        self, session_id: str, after_seq: int, limit: int
    ) -> list[SessionEventRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT seq, session_id, kind, payload_json, created_at
                FROM session_events
                WHERE session_id = ? AND seq > ?
                ORDER BY seq ASC
                LIMIT ?
                """,
                (session_id, after_seq, limit),
            ).fetchall()
        return [
            SessionEventRecord(
                seq=int(row["seq"]),
                session_id=str(row["session_id"]),
                kind=str(row["kind"]),
                payload=dict(json.loads(str(row["payload_json"]))),
                created_at=str(row["created_at"]),
            )
            for row in rows
        ]

    # ----- pending questions -----

    async def save_question(self, question: PendingQuestionRecord) -> None:
        async with self._lock:
            await asyncio.to_thread(self._save_question_sync, question)

    def _save_question_sync(self, q: PendingQuestionRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pending_questions (
                    question_id, session_id, thread, kind, payload_json, resolved, answer_json,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(question_id) DO UPDATE SET
                    resolved=excluded.resolved,
                    answer_json=excluded.answer_json
                """,
                (
                    q.question_id,
                    q.session_id,
                    q.thread,
                    q.kind,
                    q.model_dump_json(),
                    1 if q.resolved else 0,
                    json.dumps(q.answer_payload) if q.answer_payload is not None else None,
                    q.created_at,
                ),
            )

    async def resolve_question(
        self, question_id: str, answer_payload: dict[str, Any] | None
    ) -> None:
        async with self._lock:
            await asyncio.to_thread(self._resolve_question_sync, question_id, answer_payload)

    def _resolve_question_sync(
        self, question_id: str, answer_payload: dict[str, Any] | None
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE pending_questions
                SET resolved = 1, answer_json = ?
                WHERE question_id = ?
                """,
                (json.dumps(answer_payload) if answer_payload is not None else None, question_id),
            )

    async def list_questions(
        self, *, session_id: str | None = None, unresolved_only: bool = True
    ) -> list[PendingQuestionRecord]:
        async with self._lock:
            return await asyncio.to_thread(self._list_questions_sync, session_id, unresolved_only)

    def _list_questions_sync(
        self, session_id: str | None, unresolved_only: bool
    ) -> list[PendingQuestionRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if unresolved_only:
            clauses.append("resolved = 0")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT payload_json, resolved, answer_json FROM pending_questions "
                f"{where} ORDER BY created_at ASC",
                params,
            ).fetchall()
        result: list[PendingQuestionRecord] = []
        for row in rows:
            item = PendingQuestionRecord.model_validate_json(str(row["payload_json"]))
            ans = json.loads(str(row["answer_json"])) if row["answer_json"] else None
            result.append(
                item.model_copy(update={"resolved": bool(row["resolved"]), "answer_payload": ans})
            )
        return result

    # ----- orchestrator messages -----

    async def append_orchestrator_message(self, message: OrchestratorMessageRecord) -> None:
        async with self._lock:
            await asyncio.to_thread(self._append_orchestrator_message_sync, message)

    def _append_orchestrator_message_sync(self, m: OrchestratorMessageRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO orchestrator_messages (id, role, content, tool_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    m.id,
                    m.role,
                    m.content,
                    m.tool.model_dump_json() if m.tool is not None else None,
                    m.created_at,
                ),
            )

    async def list_orchestrator_messages(self, limit: int = 200) -> list[OrchestratorMessageRecord]:
        async with self._lock:
            return await asyncio.to_thread(self._list_orchestrator_messages_sync, limit)

    def _list_orchestrator_messages_sync(self, limit: int) -> list[OrchestratorMessageRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, role, content, tool_json, created_at
                FROM orchestrator_messages
                ORDER BY rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        messages: list[OrchestratorMessageRecord] = []
        for row in reversed(rows):
            tool = (
                OrchestratorToolCall.model_validate_json(str(row["tool_json"]))
                if row["tool_json"]
                else None
            )
            messages.append(
                OrchestratorMessageRecord(
                    id=str(row["id"]),
                    role=row["role"],
                    content=str(row["content"]),
                    tool=tool,
                    created_at=str(row["created_at"]),
                )
            )
        return messages

    async def clear_orchestrator_messages(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._clear_orchestrator_messages_sync)

    def _clear_orchestrator_messages_sync(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM orchestrator_messages")

    # ----- preferences -----

    async def get_preferences(self) -> UiPreferences:
        async with self._lock:
            return await asyncio.to_thread(self._get_preferences_sync)

    def _get_preferences_sync(self) -> UiPreferences:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM preferences WHERE key = 'ui_preferences'"
            ).fetchone()
        if row is None:
            return UiPreferences()
        return UiPreferences.model_validate_json(str(row["value_json"]))

    async def save_preferences(self, prefs: UiPreferences) -> UiPreferences:
        async with self._lock:
            await asyncio.to_thread(self._save_preferences_sync, prefs)
        return prefs

    def _save_preferences_sync(self, prefs: UiPreferences) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO preferences (key, value_json, updated_at)
                VALUES ('ui_preferences', ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json=excluded.value_json,
                    updated_at=excluded.updated_at
                """,
                (prefs.model_dump_json(), now),
            )

    # ----- persisted SSE stream event log -----

    async def append_stream_event(
        self, channel: str, event_type: str, payload: dict[str, Any]
    ) -> StreamEventRecord:
        async with self._lock:
            return await asyncio.to_thread(
                self._append_stream_event_sync, channel, event_type, payload
            )

    def _append_stream_event_sync(
        self, channel: str, event_type: str, payload: dict[str, Any]
    ) -> StreamEventRecord:
        now = utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO stream_events (channel, event_type, payload_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (channel, event_type, json.dumps(payload, ensure_ascii=False), now),
            )
            seq = int(cur.lastrowid or 0)
        return StreamEventRecord(
            seq=seq,
            channel=channel,
            event_type=event_type,
            payload=payload,
            created_at=now,
        )

    async def list_stream_events(
        self, channel: str, *, after_seq: int = 0, limit: int = 1000
    ) -> list[StreamEventRecord]:
        async with self._lock:
            return await asyncio.to_thread(self._list_stream_events_sync, channel, after_seq, limit)

    def _list_stream_events_sync(
        self, channel: str, after_seq: int, limit: int
    ) -> list[StreamEventRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT seq, channel, event_type, payload_json, created_at
                FROM stream_events
                WHERE channel = ? AND seq > ?
                ORDER BY seq ASC
                LIMIT ?
                """,
                (channel, after_seq, limit),
            ).fetchall()
        return [
            StreamEventRecord(
                seq=int(row["seq"]),
                channel=str(row["channel"]),
                event_type=str(row["event_type"]),
                payload=dict(json.loads(str(row["payload_json"]))),
                created_at=str(row["created_at"]),
            )
            for row in rows
        ]

    async def latest_stream_seq(self, channel: str | None = None) -> int:
        async with self._lock:
            return await asyncio.to_thread(self._latest_stream_seq_sync, channel)

    def _latest_stream_seq_sync(self, channel: str | None) -> int:
        with self._connect() as conn:
            if channel is None:
                row = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM stream_events"
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM stream_events WHERE channel = ?",
                    (channel,),
                ).fetchone()
        return int(row["max_seq"]) if row is not None else 0

    # ----- core DecisionRecord persistence -----

    async def save_decision(self, decision: DecisionRecord) -> DecisionRecord:
        async with self._lock:
            await asyncio.to_thread(self._save_decision_sync, decision)
        return decision

    def _save_decision_sync(self, decision: DecisionRecord) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO decisions (
                    id, run_id, kind, resolved, payload_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    resolved=excluded.resolved,
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                (
                    decision.id,
                    decision.run_id,
                    decision.kind,
                    1 if decision.resolved else 0,
                    decision.model_dump_json(),
                    decision.created_at,
                    now,
                ),
            )

    async def get_decision(self, decision_id: str) -> DecisionRecord | None:
        async with self._lock:
            return await asyncio.to_thread(self._get_decision_sync, decision_id)

    def _get_decision_sync(self, decision_id: str) -> DecisionRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM decisions WHERE id = ?", (decision_id,)
            ).fetchone()
        if row is None:
            return None
        return DecisionRecord.model_validate_json(str(row["payload_json"]))

    async def list_decisions(
        self, *, run_id: str | None = None, unresolved_only: bool = False
    ) -> list[DecisionRecord]:
        async with self._lock:
            return await asyncio.to_thread(self._list_decisions_sync, run_id, unresolved_only)

    def _list_decisions_sync(
        self, run_id: str | None, unresolved_only: bool
    ) -> list[DecisionRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if unresolved_only:
            clauses.append("resolved = 0")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT payload_json FROM decisions {where} ORDER BY created_at ASC",
                params,
            ).fetchall()
        return [DecisionRecord.model_validate_json(str(row["payload_json"])) for row in rows]
