"""FastAPI application for the global Fugue Web Command Center."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend import __version__
from backend.briefing import BriefingService
from backend.database import WebStore
from backend.event_bus import EventBus, parse_last_event_id
from backend.github_global import GlobalGithubService
from backend.mcp_server import DirectControlPlane, create_fugue_mcp_server
from backend.models import (
    AnswerQuestionRequest,
    LaunchBatchAnalysisRequest,
    LaunchSessionRequest,
    OrchestratorSendRequest,
    RegisterWorkspaceRequest,
    ResolveDecisionRequest,
    ScanWorkspacesRequest,
    SendThreadMessageRequest,
    SessionKind,
    SettingItem,
    ThreadControlRequest,
    TicketCommentRequest,
    UiPreferences,
    UpdateSettingRequest,
    VerifyMergeApprovalRequest,
)
from backend.orchestrator import OrchestratorService
from backend.security import LOCALHOST_ORIGIN_REGEX, enforce_localhost_origin
from backend.session_manager import SessionManager
from backend.telemetry import build_telemetry_summary, read_session_diff
from backend.voice import SpeechToTextService, VoiceService
from fugue.configfiles import ConfigFiles, Scope
from fugue.core.decisions import (
    ApprovalBindingError,
    DecisionPolicyError,
    DecisionRecord,
    PullRequestReadinessInput,
    ReadinessError,
    SelectionError,
    WorkItemReadinessInput,
    evaluate_pr_readiness,
    evaluate_work_item_readiness,
    resolve_decision,
    verify_merge_approval,
)
from fugue.core.settings import Settings
from fugue.errors import FugueError


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1)
    voice: str = ""
    rate: float = 1.04
    pitch: float = 0.95


class ReviewCommentRequest(BaseModel):
    file: str = Field(min_length=1)
    line: int = Field(ge=1)
    body: str = Field(min_length=1)


class McpWritesToggleRequest(BaseModel):
    paused: bool


class PruneWorktreesRequest(BaseModel):
    remove_clean_merged: bool = True


@dataclass
class AppRuntime:
    store: WebStore
    bus: EventBus
    github: GlobalGithubService
    sessions: SessionManager
    orchestrator: OrchestratorService
    control: DirectControlPlane
    mcp_server: Any


def default_db_path() -> Path:
    env_path = os.environ.get("FUGUE_WEB_DB")
    if env_path:
        return Path(env_path).expanduser().resolve()
    return (Path.home() / ".config" / "fugue" / "web.db").resolve()


def default_frontend_dist() -> Path:
    return (Path(__file__).resolve().parent.parent / "frontend" / "dist").resolve()


def create_app(
    *,
    db_path: Path | None = None,
    frontend_dist: Path | None = None,
    auto_scan_workspaces: bool = True,
) -> FastAPI:
    store = WebStore(db_path or default_db_path())
    bus = EventBus(store)
    github = GlobalGithubService(store)
    sessions = SessionManager(store, bus, github)
    orchestrator = OrchestratorService(store, bus, github, sessions)
    briefing = BriefingService(store, github, sessions)
    voice_service = VoiceService()
    stt_service = SpeechToTextService()
    control = DirectControlPlane(store, bus, github, sessions)
    mcp_server = create_fugue_mcp_server(control)
    mcp_http_app = mcp_server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        host="127.0.0.1",
    )
    runtime = AppRuntime(
        store=store,
        bus=bus,
        github=github,
        sessions=sessions,
        orchestrator=orchestrator,
        control=control,
        mcp_server=mcp_server,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await store.initialize()
        await store.mark_orphaned_sessions_stopped()
        if auto_scan_workspaces:
            prefs = await store.get_preferences()
            roots = list(prefs.workspace_scan_roots)
            cwd_str = str(Path.cwd())
            if cwd_str not in roots:
                roots.append(cwd_str)
            with suppress(Exception):
                await github.scan_workspaces(roots)
        async with mcp_server.session_manager.run():
            yield
        await sessions.shutdown()

    app = FastAPI(
        title="Fugue Web Command Center",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.runtime = runtime

    app.middleware("http")(enforce_localhost_origin)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=LOCALHOST_ORIGIN_REGEX,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    # ----- Health -----

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        all_sessions = await store.list_sessions(limit=100)
        active = [
            s for s in all_sessions if s.status.value in ("queued", "running", "waiting", "held")
        ]
        pending_q = await store.list_questions(unresolved_only=True)
        workspaces = await store.list_workspaces()
        _, token_source = github.resolve_token()
        return {
            "status": "online",
            "version": __version__,
            "db_path": str(store.db_path),
            "active_sessions": len(active),
            "total_sessions": len(all_sessions),
            "pending_questions": len(pending_q),
            "workspaces": len(workspaces),
            "github_token_source": token_source,
        }

    # ----- AI Mission Briefing & Dashboard Telemetry -----

    @app.get("/api/briefing")
    async def get_briefing() -> dict[str, Any]:
        return await briefing.build()

    # ----- Local Offline Neural JARVIS Voice Synthesis (kokoro-onnx) -----

    @app.get("/api/voice/voices")
    async def list_voices() -> dict[str, Any]:
        return {
            "voices": voice_service.list_voices(),
            "status": voice_service.status(),
            "stt": stt_service.status(),
        }

    @app.post("/api/voice/speak")
    async def speak_text(body: SpeakRequest) -> Response:
        try:
            audio = await voice_service.synthesize(
                body.text,
                voice=body.voice,
                rate=body.rate,
                pitch=body.pitch,
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Voice synthesis failed: {exc}") from exc
        if not audio:
            raise HTTPException(status_code=400, detail="Nothing to speak")
        return Response(content=audio, media_type="audio/wav")

    @app.post("/api/voice/transcribe")
    async def transcribe_audio(request: Request) -> dict[str, Any]:
        audio_bytes = await request.body()
        if not audio_bytes:
            raise HTTPException(status_code=400, detail="Empty audio payload")
        if len(audio_bytes) > 15 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Audio clip too large (max 15 MB)")
        try:
            return await stt_service.transcribe(audio_bytes)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Transcription failed: {exc}") from exc

    # ----- Global GitHub Explorer -----

    @app.get("/api/github/viewer")
    async def github_viewer() -> dict[str, Any]:
        return (await github.viewer()).model_dump(mode="json")

    @app.get("/api/github/repos")
    async def github_repos(limit: int = Query(default=100, ge=1, le=100)) -> dict[str, Any]:
        try:
            repos = await github.list_repos(limit=limit)
            return {"repos": [r.model_dump(mode="json") for r in repos]}
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/github/projects")
    async def github_projects() -> dict[str, Any]:
        try:
            projects = await github.list_projects()
            return {"projects": [p.model_dump(mode="json") for p in projects]}
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/github/projects/{project_id}/items")
    async def github_project_items(
        project_id: str, limit: int = Query(default=100, ge=1, le=100)
    ) -> dict[str, Any]:
        try:
            items = await github.list_project_items(project_id, limit=limit)
            return {"items": [i.model_dump(mode="json") for i in items]}
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/github/tickets")
    async def github_tickets(
        repo: str | None = None,
        state: Literal["open", "closed", "all"] = "open",
        search: str = "",
        issue_type: str = "",
        limit: int = Query(default=60, ge=1, le=100),
    ) -> dict[str, Any]:
        try:
            tickets = await github.list_tickets(
                repo=repo or None,
                state=state,
                search=search,
                issue_type=issue_type,
                limit=limit,
            )
            return {"tickets": [t.model_dump(mode="json") for t in tickets]}
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/github/ticket-tree")
    async def github_ticket_tree(
        repo: str | None = None,
        state: Literal["open", "closed", "all"] = "open",
        mode: Literal["hierarchy", "dependencies"] = "hierarchy",
        limit: int = Query(default=80, ge=1, le=150),
    ) -> dict[str, Any]:
        try:
            return await github.get_ticket_tree(
                repo=repo or None,
                state=state,
                mode=mode,
                limit=limit,
            )
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/github/tickets/{owner}/{repo}/{number}")
    async def github_ticket_detail(owner: str, repo: str, number: int) -> dict[str, Any]:
        try:
            return await github.get_ticket_detail(f"{owner}/{repo}", number)
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/github/tickets/{owner}/{repo}/{number}/comments")
    async def github_comment_ticket(
        owner: str, repo: str, number: int, body: TicketCommentRequest
    ) -> dict[str, Any]:
        try:
            comment = await github.comment_ticket(f"{owner}/{repo}", number, body.body)
            return {"comment": comment}
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/github/pulls")
    async def github_pulls(
        repo: str | None = None,
        state: Literal["open", "closed", "all"] = "open",
        limit: int = Query(default=40, ge=1, le=100),
    ) -> dict[str, Any]:
        try:
            pulls = await github.list_pulls(repo=repo or None, state=state, limit=limit)
            return {"pulls": [p.model_dump(mode="json") for p in pulls]}
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ----- Local Workspaces & Worktrees -----

    @app.get("/api/workspaces")
    async def list_workspaces() -> dict[str, Any]:
        workspaces = await store.list_workspaces()
        enriched: list[dict[str, Any]] = []
        for ws in workspaces:
            data = ws.model_dump(mode="json")
            data["worktrees"] = await github.list_worktrees(ws.path)
            enriched.append(data)
        return {"workspaces": enriched}

    @app.post("/api/workspaces")
    async def register_workspace(body: RegisterWorkspaceRequest) -> dict[str, Any]:
        try:
            ws = await github.register_workspace(
                body.path, project_number=body.project_number, auto_discovered=False
            )
            return {"workspace": ws.model_dump(mode="json")}
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/workspaces/scan")
    async def scan_workspaces(body: ScanWorkspacesRequest) -> dict[str, Any]:
        prefs = await store.get_preferences()
        roots = body.roots or prefs.workspace_scan_roots
        found = await github.scan_workspaces(roots)
        return {"discovered": [w.model_dump(mode="json") for w in found]}

    @app.delete("/api/workspaces/{owner}/{repo}")
    async def delete_workspace(owner: str, repo: str) -> dict[str, Any]:
        removed = await store.delete_workspace(f"{owner}/{repo}")
        if not removed:
            raise HTTPException(status_code=404, detail="Workspace not found")
        return {"deleted": True}

    @app.post("/api/workspaces/{owner}/{repo}/prune-worktrees")
    async def prune_workspace_worktrees(
        owner: str, repo: str, body: PruneWorktreesRequest | None = None
    ) -> dict[str, Any]:
        req = body or PruneWorktreesRequest()
        try:
            return await github.prune_worktrees(
                f"{owner}/{repo}", remove_clean_merged=req.remove_clean_merged
            )
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ----- External MCP Control & Kill Switch -----

    @app.get("/api/mcp/status")
    async def get_mcp_status() -> dict[str, Any]:
        prefs = await store.get_preferences()
        return {
            "writes_paused": prefs.mcp_writes_paused,
            "endpoint": "/mcp",
            "token_required": bool(os.environ.get("FUGUE_MCP_TOKEN", "").strip()),
        }

    @app.post("/api/mcp/writes")
    async def set_mcp_writes(body: McpWritesToggleRequest) -> dict[str, Any]:
        prefs = await store.get_preferences()
        updated = await store.save_preferences(
            prefs.model_copy(update={"mcp_writes_paused": body.paused})
        )
        rec = await bus.publish(
            "global",
            {"type": "mcp_writes_changed", "writes_paused": updated.mcp_writes_paused},
        )
        return {"writes_paused": updated.mcp_writes_paused, "seq": rec.seq}

    # ----- Sessions (M-Analysis, S-Units, Full Runs, Questions, Delivery) -----

    @app.get("/api/sessions")
    async def list_sessions(
        kind: SessionKind | None = None,
        repo: str | None = None,
        limit: int = Query(default=100, ge=1, le=200),
    ) -> dict[str, Any]:
        items = await store.list_sessions(kind=kind, repo=repo or None, limit=limit)
        return {"sessions": [s.model_dump(mode="json") for s in items]}

    @app.post("/api/sessions")
    async def launch_session(body: LaunchSessionRequest) -> dict[str, Any]:
        try:
            summary = await sessions.launch(body)
            return {"session": summary.model_dump(mode="json")}
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sessions/batch-analysis")
    async def launch_batch_analysis(body: LaunchBatchAnalysisRequest) -> dict[str, Any]:
        launched: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for num in body.ticket_numbers:
            try:
                summary = await sessions.launch(
                    LaunchSessionRequest(
                        kind=SessionKind.LOGIC,
                        repo=body.repo,
                        ticket_number=num,
                        workspace_path=body.workspace_path,
                        project_number=body.project_number,
                        auto=body.auto,
                        simulation=body.simulation,
                    )
                )
                launched.append(summary.model_dump(mode="json"))
            except FugueError as exc:
                errors.append({"ticket_number": num, "error": str(exc)})
        return {"sessions": launched, "errors": errors}

    @app.get("/api/sessions/{session_id}")
    async def get_session(session_id: str) -> dict[str, Any]:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        events = await store.list_events(session_id, limit=500)
        questions = await store.list_questions(session_id=session_id, unresolved_only=False)
        return {
            "session": session.model_dump(mode="json"),
            "events": [e.model_dump(mode="json") for e in events],
            "questions": [q.model_dump(mode="json") for q in questions],
        }

    @app.get("/api/sessions/{session_id}/events")
    async def get_session_events(
        session_id: str,
        after_seq: int = Query(default=0, ge=0),
        limit: int = Query(default=500, ge=1, le=1000),
    ) -> dict[str, Any]:
        events = await store.list_events(session_id, after_seq=after_seq, limit=limit)
        return {"events": [e.model_dump(mode="json") for e in events]}

    @app.get("/api/sessions/{session_id}/agents/{agent}/log")
    async def get_agent_log(
        session_id: str,
        agent: str,
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        return await sessions.read_agent_log(session_id, agent, offset=offset, limit=limit)

    @app.get("/api/sessions/{session_id}/diff")
    async def get_session_diff(session_id: str) -> dict[str, Any]:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        events = await store.list_events(session_id, limit=1000)
        return await read_session_diff(session, events, github=github)

    @app.post("/api/sessions/{session_id}/review-comments")
    async def add_session_review_comment(
        session_id: str, body: ReviewCommentRequest
    ) -> dict[str, Any]:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        routed = False
        with suppress(FugueError):
            await sessions.send_thread_message(
                session_id,
                thread_name="implementer",
                text=f"Review comment on {body.file}:{body.line}: {body.body}",
            )
            routed = True
        comment_payload = {
            "id": f"rc-{session_id[:6]}-{body.line}",
            "file": body.file,
            "line": body.line,
            "author": "developer",
            "body": body.body,
            "routed_to_implementer": routed,
        }
        ev = await store.append_event(session_id, "review_comment", comment_payload)
        comment_payload["id"] = f"rc-{ev.seq}"
        comment_payload["created_at"] = ev.created_at
        stream_rec = await bus.publish(
            f"session:{session_id}",
            {"type": "review_comment", "session_id": session_id, "comment": comment_payload},
        )
        return {"comment": comment_payload, "routed_to_implementer": routed, "seq": stream_rec.seq}

    @app.get("/api/telemetry/summary")
    async def get_telemetry_summary(limit: int = Query(default=40, ge=1, le=100)) -> dict[str, Any]:
        recent_sessions = await store.list_sessions(limit=limit)
        events_by_session: dict[str, list[Any]] = {}
        for s in recent_sessions:
            events_by_session[s.id] = await store.list_events(s.id, limit=1000)
        return build_telemetry_summary(recent_sessions, events_by_session)

    @app.post("/api/sessions/{session_id}/questions/{question_id}/answer")
    async def answer_session_question(
        session_id: str, question_id: str, body: AnswerQuestionRequest
    ) -> dict[str, Any]:
        ok = await sessions.answer_question(session_id, question_id, body)
        if not ok:
            raise HTTPException(
                status_code=404, detail="Pending question not found or already resolved"
            )
        return {"answered": True}

    @app.post("/api/sessions/{session_id}/threads/message")
    async def send_thread_message(
        session_id: str, body: SendThreadMessageRequest
    ) -> dict[str, Any]:
        try:
            return await sessions.send_thread_message(
                session_id,
                thread_name=body.thread,
                text=body.text,
                question_id=body.question_id,
            )
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sessions/{session_id}/threads/control")
    async def control_thread(session_id: str, body: ThreadControlRequest) -> dict[str, Any]:
        try:
            return await sessions.control_thread(
                session_id, thread_name=body.thread, action=body.action
            )
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sessions/{session_id}/stop")
    async def stop_session(session_id: str) -> dict[str, Any]:
        summary = await sessions.stop_session(session_id)
        if summary is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return {"session": summary.model_dump(mode="json")}

    @app.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str) -> dict[str, Any]:
        await sessions.stop_session(session_id)
        deleted = await store.delete_session(session_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Session not found")
        await bus.publish("global", {"type": "session_deleted", "session_id": session_id})
        return {"deleted": True}

    # ----- Global Pending Decisions Queue (delegates policy to fugue.core.decisions) -----

    @app.get("/api/questions")
    async def list_pending_questions(unresolved_only: bool = True) -> dict[str, Any]:
        qs = await store.list_questions(unresolved_only=unresolved_only)
        return {"questions": [q.model_dump(mode="json") for q in qs]}

    @app.get("/api/decisions")
    async def list_decisions(
        run_id: str | None = None,
        unresolved_only: bool = False,
    ) -> dict[str, Any]:
        items = await store.list_decisions(run_id=run_id, unresolved_only=unresolved_only)
        latest_seq = await store.latest_stream_seq("global")
        return {
            "decisions": [d.model_dump(mode="json") for d in items],
            "latest_seq": latest_seq,
        }

    @app.post("/api/decisions")
    async def create_decision(body: DecisionRecord) -> dict[str, Any]:
        saved = await store.save_decision(body)
        record = await bus.publish(
            "global",
            {"type": "decision_created", "decision": saved.model_dump(mode="json")},
        )
        return {"decision": saved.model_dump(mode="json"), "seq": record.seq}

    @app.post("/api/decisions/{decision_id}/resolve")
    async def resolve_decision_endpoint(
        decision_id: str, body: ResolveDecisionRequest
    ) -> dict[str, Any]:
        existing = await store.get_decision(decision_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Decision not found")
        try:
            outcome = resolve_decision(
                existing,
                choice=body.choice,
                expected_head_sha=body.expected_head_sha,
                actor=body.actor,
            )
        except (ReadinessError, ApprovalBindingError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (SelectionError, DecisionPolicyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        await store.save_decision(outcome.decision)
        event_record = await bus.publish(
            "global",
            {
                "type": "decision_resolved",
                "decision": outcome.decision.model_dump(mode="json"),
                "declined": outcome.declined,
                "approval_binding": (
                    outcome.approval_binding.model_dump(mode="json")
                    if outcome.approval_binding is not None
                    else None
                ),
            },
        )
        return {
            "decision": outcome.decision.model_dump(mode="json"),
            "declined": outcome.declined,
            "approval_binding": (
                outcome.approval_binding.model_dump(mode="json")
                if outcome.approval_binding is not None
                else None
            ),
            "seq": event_record.seq,
        }

    @app.post("/api/decisions/{decision_id}/verify-merge")
    async def verify_decision_merge_approval(
        decision_id: str, body: VerifyMergeApprovalRequest
    ) -> dict[str, Any]:
        existing = await store.get_decision(decision_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Decision not found")
        if existing.approval_binding is None:
            raise HTTPException(
                status_code=409,
                detail=f"Decision {decision_id!r} has no recorded merge approval binding.",
            )
        verification = verify_merge_approval(
            existing.approval_binding,
            current_head_sha=body.current_head_sha,
            current_base_branch=body.current_base_branch,
            pr_state=body.pr_state,
        )
        return verification.model_dump(mode="json")

    @app.post("/api/decisions/readiness/pr")
    async def check_pr_readiness(body: PullRequestReadinessInput) -> dict[str, Any]:
        return evaluate_pr_readiness(body).model_dump(mode="json")

    @app.post("/api/decisions/readiness/work-item")
    async def check_work_item_readiness(body: WorkItemReadinessInput) -> dict[str, Any]:
        return evaluate_work_item_readiness(body).model_dump(mode="json")

    @app.post("/api/decisions/stop-all")
    async def stop_all_runs_endpoint() -> dict[str, Any]:
        stopped_sessions: list[str] = []
        for sid in list(sessions.live_sessions().keys()):
            summary = await sessions.stop_session(sid)
            if summary is not None:
                stopped_sessions.append(sid)
        event_record = await bus.publish(
            "global",
            {"type": "runs_stopped", "stopped_sessions": stopped_sessions},
        )
        return {"stopped_sessions": stopped_sessions, "seq": event_record.seq}

    # ----- Historical .fugue/runs/*.jsonl -----

    @app.get("/api/history/runs")
    async def list_historical_runs(limit: int = Query(default=80, ge=1, le=200)) -> dict[str, Any]:
        runs = await sessions.list_historical_runs(limit=limit)
        return {"runs": [r.model_dump(mode="json") for r in runs]}

    @app.get("/api/history/runs/events")
    async def read_historical_run_events(
        file_path: str, limit: int = Query(default=500, ge=1, le=2000)
    ) -> dict[str, Any]:
        try:
            events = await sessions.read_historical_run(file_path, limit=limit)
            return {"events": events}
        except FugueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ----- Global Fugue Orchestrator -----

    @app.get("/api/orchestrator/messages")
    async def list_orchestrator_messages(
        limit: int = Query(default=200, ge=1, le=500),
    ) -> dict[str, Any]:
        msgs = await store.list_orchestrator_messages(limit=limit)
        return {"messages": [m.model_dump(mode="json") for m in msgs]}

    @app.get("/api/orchestrator/tools")
    async def list_orchestrator_tools() -> dict[str, Any]:
        return {
            "tools": [
                {
                    "name": t.name,
                    "description": t.description,
                    "read_only": t.read_only,
                }
                for t in orchestrator.tools()
            ]
        }

    @app.post("/api/orchestrator/messages")
    async def send_orchestrator_message(body: OrchestratorSendRequest) -> dict[str, Any]:
        msg = await orchestrator.send(body.text, mode_override=body.mode)
        return {"message": msg.model_dump(mode="json")}

    @app.post("/api/orchestrator/interrupt")
    async def interrupt_orchestrator() -> dict[str, Any]:
        await orchestrator.interrupt()
        return {"interrupted": True}

    @app.post("/api/orchestrator/reset")
    async def reset_orchestrator() -> dict[str, Any]:
        await orchestrator.reset()
        return {"reset": True}

    # ----- Single-User Preferences & Fugue Core Settings -----

    @app.get("/api/preferences")
    async def get_preferences() -> dict[str, Any]:
        return (await store.get_preferences()).model_dump(mode="json")

    @app.put("/api/preferences")
    async def update_preferences(body: UiPreferences) -> dict[str, Any]:
        saved = await store.save_preferences(body)
        await bus.publish(
            "global", {"type": "preferences_updated", "preferences": saved.model_dump(mode="json")}
        )
        return saved.model_dump(mode="json")

    @app.get("/api/settings")
    async def get_core_settings(workspace_path: str | None = None) -> dict[str, Any]:
        files = ConfigFiles(Path(workspace_path)) if workspace_path else ConfigFiles()
        settings = Settings(files)
        items = [
            SettingItem(
                key=s.key,
                value=None
                if s.secret
                else (str(s.value) if isinstance(s.value, Path) else s.value),
                shown=s.shown,
                source=s.source,
                local_only=s.local_only,
                secret=s.secret,
            ).model_dump(mode="json")
            for s in settings.all()
        ]
        return {"settings": items, "ignored": settings.ignored()}

    @app.put("/api/settings")
    async def update_core_setting(body: UpdateSettingRequest) -> dict[str, Any]:
        files = ConfigFiles(Path(body.workspace_path)) if body.workspace_path else ConfigFiles()
        settings = Settings(files)
        try:
            scope = Scope(body.scope)
            if body.value is None or body.value == "":
                path = settings.unset(body.key, scope)
            else:
                path = settings.set(body.key, body.value, scope)
            updated = settings.get(body.key)
            return {
                "path": str(path),
                "setting": SettingItem(
                    key=updated.key,
                    value=None
                    if updated.secret
                    else (str(updated.value) if isinstance(updated.value, Path) else updated.value),
                    shown=updated.shown,
                    source=updated.source,
                    local_only=updated.local_only,
                    secret=updated.secret,
                ).model_dump(mode="json"),
            }
        except FugueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ----- Persisted Sequence-Numbered SSE Streams (Last-Event-ID resume) -----

    def _sse_response(
        channel: str,
        *,
        last_event_id_header: str | None,
        last_event_id_query: int | None,
        max_events: int | None = None,
    ) -> StreamingResponse:
        cursor = parse_last_event_id(last_event_id_header, last_event_id_query)
        return StreamingResponse(
            bus.stream_sse(channel, last_event_id=cursor, max_events=max_events),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/events/log")
    async def list_stream_event_log(
        channel: str = "global",
        after_seq: int = Query(default=0, ge=0),
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> dict[str, Any]:
        items = await store.list_stream_events(channel, after_seq=after_seq, limit=limit)
        return {
            "channel": channel,
            "events": [e.model_dump(mode="json") for e in items],
            "latest_seq": await store.latest_stream_seq(channel),
        }

    @app.get("/api/events/wait")
    async def wait_for_stream_events(
        channel: str = "global",
        after_seq: int = Query(default=0, ge=0),
        timeout_sec: float = Query(default=20.0, ge=0.05, le=60.0),
        max_events: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        return await control.wait_events(
            channel=channel,
            after_seq=after_seq,
            timeout_sec=timeout_sec,
            max_events=max_events,
        )

    @app.get("/api/events")
    @app.get("/api/events/global")
    async def sse_global(
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
        after_seq: int | None = Query(default=None, ge=0),
        max_events: int | None = Query(default=None, ge=1, le=500),
    ) -> StreamingResponse:
        return _sse_response(
            "global",
            last_event_id_header=last_event_id,
            last_event_id_query=after_seq,
            max_events=max_events,
        )

    @app.get("/api/events/orchestrator")
    async def sse_orchestrator(
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
        after_seq: int | None = Query(default=None, ge=0),
        max_events: int | None = Query(default=None, ge=1, le=500),
    ) -> StreamingResponse:
        return _sse_response(
            "orchestrator",
            last_event_id_header=last_event_id,
            last_event_id_query=after_seq,
            max_events=max_events,
        )

    @app.get("/api/events/sessions/{session_id}")
    async def sse_session(
        session_id: str,
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
        after_seq: int | None = Query(default=None, ge=0),
        max_events: int | None = Query(default=None, ge=1, le=500),
    ) -> StreamingResponse:
        return _sse_response(
            f"session:{session_id}",
            last_event_id_header=last_event_id,
            last_event_id_query=after_seq,
            max_events=max_events,
        )

    # ----- Streamable HTTP MCP Endpoint (/mcp, localhost-only) -----

    for route in mcp_http_app.routes:
        app.router.routes.append(route)

    # ----- Built SPA Static Serving -----

    dist = frontend_dist or default_frontend_dist()
    assets_dir = dist / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    async def spa_fallback(full_path: str) -> Any:
        if (
            full_path.startswith("api/")
            or full_path.startswith("ws/")
            or full_path == "mcp"
            or full_path.startswith("mcp/")
        ):
            raise HTTPException(status_code=404, detail="Not found")
        index_file = dist / "index.html"
        if index_file.is_file():
            candidate = (dist / full_path).resolve()
            if full_path and candidate.is_file() and candidate.is_relative_to(dist):
                return FileResponse(str(candidate))
            return FileResponse(str(index_file))
        return {
            "name": "Fugue Web Command Center API",
            "version": __version__,
            "hint": "Build frontend in src/frontend (`npm run build`) or run Vite dev server.",
        }

    return app


app = create_app()
