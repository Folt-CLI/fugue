"""Concurrent session manager bridging `fugue.core` flows to FastAPI, SQLite, and SSE."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from backend.database import WebStore
from backend.event_bus import EventBus
from backend.github_global import GlobalGithubService
from backend.models import (
    AnswerQuestionRequest,
    HistoricalRunSummary,
    LaunchSessionRequest,
    SessionKind,
    SessionStatus,
    SessionSummary,
    StepProgress,
    utc_now_iso,
)
from backend.reporter import WebReporter, deserialize_answer
from backend.simulator import run_simulated_flow
from fugue.core.agents.conversation import ConversationThread
from fugue.core.flow import Flow
from fugue.core.reporting import (
    ConversationMessage,
    ConversationOutput,
    ConversationReply,
    RunStopped,
    StopReason,
)
from fugue.core.work import DeliveryFlow, RunFlow, WorkConfig
from fugue.core.work.logic import LogicFlow
from fugue.core.work.question.flow import QuestionFlow
from fugue.core.work.unit import UnitFlow
from fugue.errors import FlowStopped, FugueError


@dataclass
class LiveSession:
    """In-memory handle for a running or recently finished session."""

    summary: SessionSummary
    reporter: WebReporter
    task: asyncio.Task[None] | None = None
    flow: Flow[Any, Any, Any] | None = None
    conversation: ConversationThread | None = None
    simulated_threads: dict[str, list[dict[str, str]]] = field(default_factory=dict)


class SessionManager:
    """Manages concurrent Fugue flows across all registered repositories."""

    def __init__(
        self,
        store: WebStore,
        bus: EventBus,
        github: GlobalGithubService,
    ) -> None:
        self._store = store
        self._bus = bus
        self._github = github
        self._live: dict[str, LiveSession] = {}

    def live_sessions(self) -> dict[str, LiveSession]:
        return dict(self._live)

    async def launch(self, req: LaunchSessionRequest) -> SessionSummary:
        prefs = await self._store.get_preferences()
        active_count = sum(
            1
            for item in self._live.values()
            if item.reporter.session.status
            in (
                SessionStatus.QUEUED,
                SessionStatus.RUNNING,
                SessionStatus.WAITING,
                SessionStatus.HELD,
            )
        )
        if active_count >= prefs.max_concurrent_sessions:
            raise FugueError(
                f"Concurrent session limit reached ({prefs.max_concurrent_sessions}). "
                "Stop a session or raise `max_concurrent_sessions` in System Config."
            )

        workspace_path = req.workspace_path or ""
        project_number = req.project_number
        if not workspace_path:
            ws = await self._store.get_workspace_by_slug(req.repo)
            if ws is not None:
                workspace_path = ws.path
                if project_number is None:
                    project_number = ws.project_number

        if not req.simulation and not workspace_path:
            raise FugueError(
                f"No local workspace registered for {req.repo}. "
                "Register its local checkout in Settings -> Workspaces, or enable Simulation Mode."
            )

        now = utc_now_iso()
        session_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{req.kind.value}-{uuid4().hex[:6]}"
        summary = SessionSummary(
            id=session_id,
            kind=req.kind,
            repo=req.repo,
            workspace_path=workspace_path,
            ticket_number=req.ticket_number,
            ticket_title=req.ticket_title or f"{req.repo}#{req.ticket_number}",
            issue_type=req.issue_type,
            flow_name=req.kind.value,
            status=SessionStatus.QUEUED,
            steps=[],
            auto=req.auto,
            simulation=req.simulation,
            provider_override=req.provider_override,
            launched_by=req.launched_by,
            created_at=now,
            updated_at=now,
        )
        reporter = WebReporter(summary, self._store, self._bus)
        live = LiveSession(summary=summary, reporter=reporter)
        self._live[session_id] = live

        await self._store.save_session(summary)
        await self._bus.publish(
            "global",
            {"type": "session_created", "session": summary.model_dump(mode="json")},
        )

        live.task = asyncio.create_task(
            self._execute(live, req, workspace_path, project_number),
            name=f"fugue-session-{session_id}",
        )
        return summary

    async def _execute(
        self,
        live: LiveSession,
        req: LaunchSessionRequest,
        workspace_path: str,
        project_number: int | None,
    ) -> None:
        reporter = live.reporter
        try:
            if req.simulation:
                await run_simulated_flow(
                    req.kind,
                    req.repo,
                    req.ticket_number,
                    req.ticket_title,
                    reporter,
                    auto=req.auto,
                )
                return

            core_github = self._github.build_core_github(
                Path(workspace_path), project_number=project_number
            )
            config = WorkConfig.load()
            updates: dict[str, Any] = {"auto": req.auto}
            if req.batch_size is not None:
                updates["batch_size"] = req.batch_size
            if req.base_branch:
                updates["base_branch"] = req.base_branch
            config = config.model_copy(update=updates)

            # Optional per-session provider override via env for this flow construction
            saved_env: dict[str, str | None] = {}
            if req.provider_override:
                for key in (
                    "FUGUE_AGENTS_DELEGATOR_PROVIDER",
                    "FUGUE_AGENTS_PLAN_PROVIDER",
                    "FUGUE_AGENTS_IMPLEMENTATION_PROVIDER",
                    "FUGUE_AGENTS_REVIEWER_PROVIDER",
                ):
                    saved_env[key] = os.environ.get(key)
                    os.environ[key] = req.provider_override

            try:
                flow = self._build_flow(req.kind, core_github, config)
            finally:
                for key, old in saved_env.items():
                    if old is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = old

            live.flow = flow
            initial_steps = [
                StepProgress(
                    name=s.name,
                    status="pending",
                    parts=[{"name": p, "status": "pending"} for p in s.parts],
                )
                for s in flow.steps()
            ]
            reporter.session = reporter.session.model_copy(
                update={
                    "steps": initial_steps,
                    "total_steps": len(initial_steps),
                    "updated_at": utc_now_iso(),
                }
            )
            await self._store.save_session(reporter.session)

            if isinstance(flow, (LogicFlow, UnitFlow, RunFlow, QuestionFlow, DeliveryFlow)):
                await flow.run(req.ticket_number, reporter)
        except asyncio.CancelledError:
            if reporter.session.status not in (
                SessionStatus.STOPPED,
                SessionStatus.FINISHED,
                SessionStatus.FAILED,
            ):
                await reporter.report(
                    RunStopped(reason=StopReason.SCREEN_CLOSED, message="Stopped by operator.")
                )
        except FlowStopped as exc:
            if reporter.session.status not in (SessionStatus.STOPPED, SessionStatus.FAILED):
                await reporter.report(RunStopped(reason=StopReason.DECLINED, message=str(exc)))
        except Exception as exc:
            if reporter.session.status != SessionStatus.FAILED:
                await reporter.report(RunStopped(reason=StopReason.FAILED, message=str(exc)))
        finally:
            live.summary = reporter.session

    @staticmethod
    def _build_flow(
        kind: SessionKind, core_github: Any, config: WorkConfig
    ) -> LogicFlow | UnitFlow | RunFlow | QuestionFlow | DeliveryFlow:
        if kind is SessionKind.LOGIC:
            return LogicFlow(core_github, config)
        if kind is SessionKind.UNIT:
            return UnitFlow(core_github, config)
        if kind is SessionKind.RUN:
            return RunFlow(core_github, config)
        if kind is SessionKind.QUESTION:
            return QuestionFlow(core_github, config)
        return DeliveryFlow(core_github, config)

    # ----- interaction: questions, threads, stop -----

    async def answer_question(
        self, session_id: str, question_id: str, req: AnswerQuestionRequest
    ) -> bool:
        live = self._live.get(session_id)
        if live is None:
            return False
        answer = deserialize_answer(req)
        if live.reporter.submit_answer(question_id, answer):
            return True
        # Check if it belongs to a conversation thread
        if live.conversation is not None:
            return await live.conversation.answer_question(question_id, answer)
        return False

    async def send_thread_message(
        self,
        session_id: str,
        *,
        thread_name: str,
        text: str,
        question_id: str | None = None,
    ) -> dict[str, Any]:
        live = self._live.get(session_id)
        if live is None:
            raise FugueError(f"Session {session_id} is not active in memory.")

        if live.reporter.session.simulation:
            await live.reporter.report(ConversationMessage(thread=thread_name, text=text))
            reply_text = (
                f"[Simulated `{thread_name}` agent on {live.reporter.session.repo}"
                f"#{live.reporter.session.ticket_number}] Received steering directive: "
                f'"{text}". Current step: `{live.reporter.session.step or "init"}` '
                f"({live.reporter.session.status.value})."
            )
            await live.reporter.report(ConversationOutput(thread=thread_name, text=reply_text))
            await live.reporter.report(ConversationReply(thread=thread_name, text=reply_text))
            return {"delivered": True, "thread": thread_name, "simulated": True}

        run = live.flow.current_run if live.flow is not None else None
        if run is None:
            raise FugueError("The run has not initialized its core Run handle yet.")

        if thread_name == "conversation":
            if live.conversation is None or live.conversation.ended:
                live.conversation = await run.open_conversation()
            await live.conversation.send(text, question_id=question_id)
            return {"delivered": True, "thread": "conversation"}

        work_thread = run.connect_work_agent(thread_name)
        if work_thread is None:
            raise FugueError(f"Work agent {thread_name!r} is not available to connect.")
        await work_thread.send(text)
        return {"delivered": True, "thread": thread_name}

    async def control_thread(
        self, session_id: str, *, thread_name: str, action: str
    ) -> dict[str, Any]:
        live = self._live.get(session_id)
        if live is None:
            raise FugueError(f"Session {session_id} is not active.")
        if live.reporter.session.simulation:
            return {"ok": True, "thread": thread_name, "action": action, "simulated": True}

        run = live.flow.current_run if live.flow is not None else None
        if run is None:
            raise FugueError("Core Run is not active.")

        if thread_name == "conversation":
            if live.conversation is None:
                raise FugueError("Conversation thread is not open.")
            if action == "interrupt":
                await live.conversation.interrupt()
            elif action == "end":
                await live.conversation.request_end()
            return {"ok": True, "thread": "conversation", "action": action}

        work_thread = run.connect_work_agent(thread_name)
        if work_thread is None:
            raise FugueError(f"Work agent {thread_name!r} is not available.")
        if action == "interrupt":
            await work_thread.interrupt()
        elif action == "resume":
            await work_thread.resume()
        elif action == "end":
            await work_thread.stop_held()
        return {"ok": True, "thread": thread_name, "action": action}

    async def stop_session(self, session_id: str) -> SessionSummary | None:
        live = self._live.get(session_id)
        if live is None:
            return await self._store.get_session(session_id)
        live.reporter.cancel_pending()
        run = live.flow.current_run if live.flow is not None else None
        if run is not None and live.task is not None:
            with suppress(Exception):
                await run.close_screen(live.task)
        elif live.task is not None and not live.task.done():
            live.task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await live.task
        if live.reporter.session.status not in (
            SessionStatus.STOPPED,
            SessionStatus.FINISHED,
            SessionStatus.FAILED,
        ):
            live.reporter.session = live.reporter.session.model_copy(
                update={
                    "status": SessionStatus.STOPPED,
                    "error": live.reporter.session.error or "Stopped by operator.",
                    "active_agents": [],
                    "held_agents": [],
                    "updated_at": utc_now_iso(),
                }
            )
            await self._store.save_session(live.reporter.session)
            await self._bus.publish(
                "global",
                {
                    "type": "session_updated",
                    "session": live.reporter.session.model_dump(mode="json"),
                },
            )
        return live.reporter.session

    async def shutdown(self) -> None:
        for sid in list(self._live):
            await self.stop_session(sid)

    async def read_agent_log(
        self, session_id: str, agent: str, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any]:
        live = self._live.get(session_id)
        if live is not None:
            run = live.flow.current_run if live.flow is not None else None
            entries = (
                list(run.agent_log(agent)) if run is not None else live.reporter.agent_logs(agent)
            )
            if entries:
                end = offset + limit
                return {
                    "entries": entries[offset:end],
                    "next_offset": end if end < len(entries) else None,
                }
        events = await self._store.list_events(session_id, limit=1000)
        lines = [
            str(ev.payload.get("text", ""))
            for ev in events
            if (ev.kind == "output" and ev.payload.get("agent") == agent)
            or (
                ev.kind in ("conversation_output", "conversation_reply")
                and ev.payload.get("thread") == agent
            )
        ]
        end = offset + limit
        return {
            "entries": lines[offset:end],
            "next_offset": end if end < len(lines) else None,
        }

    # ----- historical .fugue/runs/*.jsonl across all registered workspaces -----

    async def list_historical_runs(self, *, limit: int = 80) -> list[HistoricalRunSummary]:
        workspaces = await self._store.list_workspaces()
        return await asyncio.to_thread(self._scan_historical_runs_sync, workspaces, limit)

    @staticmethod
    def _scan_historical_runs_sync(workspaces: list[Any], limit: int) -> list[HistoricalRunSummary]:
        found: list[tuple[float, HistoricalRunSummary]] = []
        for ws in workspaces:
            runs_dir = Path(ws.path) / ".fugue" / "runs"
            if not runs_dir.is_dir():
                continue
            for file in runs_dir.glob("*.jsonl"):
                try:
                    stat = file.stat()
                    lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
                if not lines:
                    continue
                flow = ""
                subject = ""
                state = "unknown"
                run_id = file.stem
                for raw_line in lines:
                    try:
                        obj = json.loads(raw_line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    run_id = str(obj.get("run_id") or run_id)
                    flow = str(obj.get("flow") or flow)
                    kind = obj.get("kind")
                    if kind == "run_started":
                        subject = str(obj.get("subject") or subject)
                        state = "running"
                    elif kind == "run_finished":
                        state = "finished"
                    elif kind == "run_stopped":
                        state = f"stopped ({obj.get('reason', '')})"
                found.append(
                    (
                        stat.st_mtime,
                        HistoricalRunSummary(
                            run_id=run_id,
                            flow=flow or "unknown",
                            repo=ws.slug,
                            workspace_path=ws.path,
                            subject=subject or run_id,
                            state=state,
                            event_count=len(lines),
                            file_path=str(file),
                            modified_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat(),
                        ),
                    )
                )
        found.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in found[:limit]]

    async def read_historical_run(
        self, file_path: str, *, limit: int = 500
    ) -> list[dict[str, Any]]:
        path = Path(file_path).resolve()
        workspaces = await self._store.list_workspaces()
        allowed = False
        for ws in workspaces:
            runs_dir = (Path(ws.path) / ".fugue" / "runs").resolve()
            if path.is_relative_to(runs_dir) and path.suffix == ".jsonl":
                allowed = True
                break
        if not allowed or not path.is_file():
            raise FugueError("Historical run file not found in any registered workspace.")
        return await asyncio.to_thread(self._read_jsonl_sync, path, limit)

    @staticmethod
    def _read_jsonl_sync(path: Path, limit: int) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines()[:limit]:
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict):
                    events.append(obj)
            except json.JSONDecodeError:
                continue
        return events
