"""Fugue MCP server for external orchestrator agents.

Exposes a concise, high-signal set of MCP tools and resources over two transports:
1. Streamable HTTP mounted directly on `fugue-web` at `http://127.0.0.1:8420/mcp`
2. Stdio CLI bridge (`fugue-mcp`) forwarding to the running local `fugue-web` daemon

All decision resolutions flow strictly through `fugue.core.decisions` (preserving readiness
checks and exact head-SHA approval binding) and attribute actions to `external-orchestrator`.
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import suppress
from typing import Any, Literal, Protocol

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from backend.database import WebStore
from backend.event_bus import EventBus
from backend.github_global import GlobalGithubService
from backend.models import (
    AnswerQuestionRequest,
    LaunchSessionRequest,
    SessionKind,
    SessionStatus,
)
from backend.session_manager import SessionManager
from backend.telemetry import read_session_diff
from fugue.core.decisions import (
    PullRequestReadinessInput,
    WorkItemReadinessInput,
    evaluate_pr_readiness,
    evaluate_work_item_readiness,
    resolve_decision,
)
from fugue.errors import FugueError

DEFAULT_MCP_ACTOR = "external-orchestrator"


class FugueControlPlane(Protocol):
    """Transport-agnostic control plane consumed by all Fugue MCP tools and resources."""

    async def list_workspaces(self) -> list[dict[str, Any]]: ...

    async def get_ticket_tree(
        self,
        *,
        repo: str | None = None,
        state: Literal["open", "closed", "all"] = "open",
        mode: Literal["hierarchy", "dependencies"] = "hierarchy",
        limit: int = 80,
    ) -> dict[str, Any]: ...

    async def check_pr_readiness(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    async def check_work_item_readiness(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    async def start_run(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    async def list_runs(
        self, *, active_only: bool = False, repo: str | None = None, limit: int = 50
    ) -> dict[str, Any]: ...

    async def get_run(self, session_id: str) -> dict[str, Any]: ...

    async def wait_events(
        self,
        *,
        channel: str = "global",
        after_seq: int = 0,
        timeout_sec: float = 20.0,
        max_events: int = 50,
    ) -> dict[str, Any]: ...

    async def read_transcript(
        self,
        session_id: str,
        *,
        role: str | None = None,
        include_tools: bool = False,
        tail: int = 50,
    ) -> dict[str, Any]: ...

    async def get_diff(self, session_id: str) -> dict[str, Any]: ...

    async def list_decisions(
        self, *, unresolved_only: bool = True, session_id: str | None = None
    ) -> dict[str, Any]: ...

    async def answer_decision(
        self,
        *,
        decision_id: str,
        choice: str,
        source: Literal["auto", "decision", "question"] = "auto",
        session_id: str | None = None,
        expected_head_sha: str | None = None,
        typed_message: bool = False,
        actor: str = DEFAULT_MCP_ACTOR,
    ) -> dict[str, Any]: ...

    async def steer_run(
        self,
        session_id: str,
        *,
        message: str,
        thread: str = "implementer",
        file: str | None = None,
        line: int | None = None,
    ) -> dict[str, Any]: ...

    async def stop_run(self, session_id: str) -> dict[str, Any]: ...

    async def stop_all(self) -> dict[str, Any]: ...


class DirectControlPlane:
    """In-process control plane sharing `fugue-web`'s live runtime directly."""

    def __init__(
        self,
        store: WebStore,
        bus: EventBus,
        github: GlobalGithubService,
        sessions: SessionManager,
    ) -> None:
        self._store = store
        self._bus = bus
        self._github = github
        self._sessions = sessions

    async def list_workspaces(self) -> list[dict[str, Any]]:
        workspaces = await self._store.list_workspaces()
        result: list[dict[str, Any]] = []
        for ws in workspaces:
            data = ws.model_dump(mode="json")
            data["worktrees"] = await self._github.list_worktrees(ws.path)
            result.append(data)
        return result

    async def get_ticket_tree(
        self,
        *,
        repo: str | None = None,
        state: Literal["open", "closed", "all"] = "open",
        mode: Literal["hierarchy", "dependencies"] = "hierarchy",
        limit: int = 80,
    ) -> dict[str, Any]:
        return await self._github.get_ticket_tree(
            repo=repo or None, state=state, mode=mode, limit=limit
        )

    async def check_pr_readiness(self, payload: dict[str, Any]) -> dict[str, Any]:
        pr = PullRequestReadinessInput.model_validate(payload)
        return evaluate_pr_readiness(pr).model_dump(mode="json")

    async def check_work_item_readiness(self, payload: dict[str, Any]) -> dict[str, Any]:
        item = WorkItemReadinessInput.model_validate(payload)
        return evaluate_work_item_readiness(item).model_dump(mode="json")

    async def _require_writes_enabled(self) -> None:
        prefs = await self._store.get_preferences()
        if prefs.mcp_writes_paused:
            raise FugueError(
                "External MCP writes are currently paused by the operator in the UI "
                "(read-only mode)."
            )

    async def start_run(self, payload: dict[str, Any]) -> dict[str, Any]:
        await self._require_writes_enabled()
        req = LaunchSessionRequest.model_validate(payload)
        summary = await self._sessions.launch(req)
        latest_seq = await self._store.latest_stream_seq("global")
        return {"session": summary.model_dump(mode="json"), "latest_seq": latest_seq}

    async def list_runs(
        self, *, active_only: bool = False, repo: str | None = None, limit: int = 50
    ) -> dict[str, Any]:
        items = await self._store.list_sessions(repo=repo or None, limit=limit)
        if active_only:
            active_states = {
                SessionStatus.QUEUED,
                SessionStatus.RUNNING,
                SessionStatus.WAITING,
                SessionStatus.HELD,
            }
            items = [s for s in items if s.status in active_states]
        latest_seq = await self._store.latest_stream_seq("global")
        return {
            "runs": [s.model_dump(mode="json") for s in items],
            "count": len(items),
            "latest_seq": latest_seq,
        }

    async def get_run(self, session_id: str) -> dict[str, Any]:
        session = await self._store.get_session(session_id)
        if session is None:
            raise FugueError(f"Session {session_id!r} not found.")
        events = await self._store.list_events(session_id, limit=500)
        questions = await self._store.list_questions(session_id=session_id, unresolved_only=False)
        decisions = await self._store.list_decisions(run_id=session_id, unresolved_only=False)
        latest_seq = await self._store.latest_stream_seq(f"session:{session_id}")
        return {
            "session": session.model_dump(mode="json"),
            "event_count": len(events),
            "latest_seq": latest_seq,
            "questions": [q.model_dump(mode="json") for q in questions],
            "decisions": [d.model_dump(mode="json") for d in decisions],
        }

    async def wait_events(
        self,
        *,
        channel: str = "global",
        after_seq: int = 0,
        timeout_sec: float = 20.0,
        max_events: int = 50,
    ) -> dict[str, Any]:
        bounded_timeout = max(0.05, min(float(timeout_sec), 60.0))
        bounded_limit = max(1, min(int(max_events), 200))
        collected: list[dict[str, Any]] = []
        seen_seq = max(0, after_seq)
        timed_out = False

        async with self._bus.subscribe(channel) as queue:
            backlog = await self._store.list_stream_events(
                channel, after_seq=seen_seq, limit=bounded_limit
            )
            for item in backlog:
                seen_seq = max(seen_seq, item.seq)
                collected.append(item.model_dump(mode="json"))

            if not collected:
                deadline = time.monotonic() + bounded_timeout
                while not collected:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    try:
                        live_item = await asyncio.wait_for(queue.get(), timeout=remaining)
                    except TimeoutError:
                        timed_out = True
                        break
                    if live_item.seq <= seen_seq:
                        continue
                    seen_seq = live_item.seq
                    collected.append(live_item.model_dump(mode="json"))
                    # Drain any immediately queued burst events without blocking
                    while len(collected) < bounded_limit:
                        try:
                            burst = queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                        if burst.seq <= seen_seq:
                            continue
                        seen_seq = burst.seq
                        collected.append(burst.model_dump(mode="json"))

        open_decisions = await self._store.list_decisions(unresolved_only=True)
        open_questions = await self._store.list_questions(unresolved_only=True)
        return {
            "channel": channel,
            "events": collected,
            "next_seq": seen_seq,
            "timed_out": timed_out,
            "pending_decisions_count": len(open_decisions) + len(open_questions),
        }

    async def read_transcript(
        self,
        session_id: str,
        *,
        role: str | None = None,
        include_tools: bool = False,
        tail: int = 50,
    ) -> dict[str, Any]:
        session = await self._store.get_session(session_id)
        if session is None:
            raise FugueError(f"Session {session_id!r} not found.")
        events = await self._store.list_events(session_id, limit=1000)

        grouped: dict[str, dict[str, Any]] = {}
        current_stage = "flow"
        for ev in events:
            if ev.kind == "step_started" and ev.payload.get("step"):
                current_stage = str(ev.payload["step"])
            ev_role = str(ev.payload.get("agent") or ev.payload.get("thread") or "engine")
            if role and ev_role.casefold() != role.casefold():
                continue

            key = f"{ev_role}::{current_stage}"
            bucket = grouped.setdefault(
                key,
                {
                    "role": ev_role,
                    "stage": current_stage,
                    "final_result": "",
                    "tool_event_count": 0,
                    "tool_events": [],
                },
            )
            if ev.kind in ("output", "conversation_output", "conversation_reply"):
                text = str(ev.payload.get("text") or "").strip()
                if text:
                    bucket["final_result"] = text
            elif ev.kind in ("part_started", "part_finished", "step_finished", "step_failed"):
                bucket["tool_event_count"] += 1
                if include_tools:
                    bucket["tool_events"].append(
                        {
                            "seq": ev.seq,
                            "kind": ev.kind,
                            "detail": str(
                                ev.payload.get("detail")
                                or ev.payload.get("message")
                                or ev.payload.get("part")
                                or ev.kind
                            ),
                            "created_at": ev.created_at,
                        }
                    )

        transcripts = list(grouped.values())[-max(1, tail) :]
        for tr in transcripts:
            if not include_tools:
                tr.pop("tool_events", None)
        return {"session_id": session_id, "transcripts": transcripts}

    async def get_diff(self, session_id: str) -> dict[str, Any]:
        session = await self._store.get_session(session_id)
        if session is None:
            raise FugueError(f"Session {session_id!r} not found.")
        events = await self._store.list_events(session_id, limit=1000)
        return await read_session_diff(session, events, github=self._github)

    async def list_decisions(
        self, *, unresolved_only: bool = True, session_id: str | None = None
    ) -> dict[str, Any]:
        core_items = await self._store.list_decisions(
            run_id=session_id or None, unresolved_only=unresolved_only
        )
        flow_questions = await self._store.list_questions(
            session_id=session_id or None, unresolved_only=unresolved_only
        )
        return {
            "decisions": [{"source": "decision", **d.model_dump(mode="json")} for d in core_items],
            "questions": [
                {"source": "question", **q.model_dump(mode="json")} for q in flow_questions
            ],
            "total": len(core_items) + len(flow_questions),
            "latest_seq": await self._store.latest_stream_seq("global"),
        }

    async def answer_decision(
        self,
        *,
        decision_id: str,
        choice: str,
        source: Literal["auto", "decision", "question"] = "auto",
        session_id: str | None = None,
        expected_head_sha: str | None = None,
        typed_message: bool = False,
        actor: str = DEFAULT_MCP_ACTOR,
    ) -> dict[str, Any]:
        await self._require_writes_enabled()
        if source in ("auto", "decision"):
            existing = await self._store.get_decision(decision_id)
            if existing is not None:
                outcome = resolve_decision(
                    existing,
                    choice=choice,
                    expected_head_sha=expected_head_sha or None,
                    actor=actor,
                )
                await self._store.save_decision(outcome.decision)
                event_rec = await self._bus.publish(
                    "global",
                    {
                        "type": "decision_resolved",
                        "actor": actor,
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
                    "source": "decision",
                    "actor": actor,
                    "decision": outcome.decision.model_dump(mode="json"),
                    "declined": outcome.declined,
                    "approval_binding": (
                        outcome.approval_binding.model_dump(mode="json")
                        if outcome.approval_binding is not None
                        else None
                    ),
                    "seq": event_rec.seq,
                }
            if source == "decision":
                raise FugueError(f"Decision {decision_id!r} not found.")

        # Live flow question (from WebReporter.ask / ConversationThread)
        target_session_id = session_id or ""
        if not target_session_id:
            open_q = await self._store.list_questions(unresolved_only=True)
            for q in open_q:
                if q.question_id == decision_id:
                    target_session_id = q.session_id
                    break
        if not target_session_id:
            raise FugueError(
                f"Pending decision or question {decision_id!r} not found (or already resolved)."
            )
        answered = await self._sessions.answer_question(
            target_session_id,
            decision_id,
            AnswerQuestionRequest(values=[choice], typed_message=typed_message),
        )
        if not answered:
            raise FugueError(
                f"Pending question {decision_id!r} on session {target_session_id!r} could not be "
                "answered (not active or already resolved)."
            )
        return {
            "source": "question",
            "actor": actor,
            "session_id": target_session_id,
            "question_id": decision_id,
            "choice": choice,
            "answered": True,
        }

    async def steer_run(
        self,
        session_id: str,
        *,
        message: str,
        thread: str = "implementer",
        file: str | None = None,
        line: int | None = None,
    ) -> dict[str, Any]:
        await self._require_writes_enabled()
        session = await self._store.get_session(session_id)
        if session is None:
            raise FugueError(f"Session {session_id!r} not found.")

        if file and line and line > 0:
            routed = False
            with suppress(FugueError):
                await self._sessions.send_thread_message(
                    session_id,
                    thread_name=thread,
                    text=f"Review comment on {file}:{line}: {message}",
                )
                routed = True
            payload = {
                "file": file,
                "line": line,
                "author": DEFAULT_MCP_ACTOR,
                "body": message,
                "routed_to_implementer": routed,
            }
            ev = await self._store.append_event(session_id, "review_comment", payload)
            payload["id"] = f"rc-{ev.seq}"
            payload["created_at"] = ev.created_at
            stream_rec = await self._bus.publish(
                f"session:{session_id}",
                {"type": "review_comment", "session_id": session_id, "comment": payload},
            )
            return {
                "delivered": routed,
                "comment": payload,
                "seq": stream_rec.seq,
            }

        return await self._sessions.send_thread_message(
            session_id, thread_name=thread, text=message
        )

    async def stop_run(self, session_id: str) -> dict[str, Any]:
        await self._require_writes_enabled()
        summary = await self._sessions.stop_session(session_id)
        if summary is None:
            raise FugueError(f"Session {session_id!r} not found.")
        return {"session": summary.model_dump(mode="json")}

    async def stop_all(self) -> dict[str, Any]:
        await self._require_writes_enabled()
        stopped: list[str] = []
        for sid in list(self._sessions.live_sessions().keys()):
            summary = await self._sessions.stop_session(sid)
            if summary is not None:
                stopped.append(sid)
        rec = await self._bus.publish(
            "global",
            {"type": "runs_stopped", "actor": DEFAULT_MCP_ACTOR, "stopped_sessions": stopped},
        )
        return {"stopped_sessions": stopped, "seq": rec.seq}


class HttpControlPlane:
    """HTTP client control plane used by the stdio `fugue-mcp` bridge against `fugue-web`."""

    def __init__(
        self, base_url: str = "http://127.0.0.1:8420", *, token: str | None = None
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token

    def _headers(self) -> dict[str, str]:
        headers = {"Origin": self._base_url}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(
            base_url=self._base_url,
            headers=self._headers(),
            timeout=timeout,
        ) as client:
            resp = await client.request(method, path, params=params, json=json_body)
        if resp.status_code >= 400:
            detail = resp.text
            with suppress(Exception):
                body = resp.json()
                if isinstance(body, dict) and body.get("detail"):
                    detail = str(body["detail"])
            raise FugueError(f"Daemon returned HTTP {resp.status_code}: {detail}")
        data = resp.json()
        return data if isinstance(data, dict) else {"result": data}

    async def list_workspaces(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/api/workspaces")
        return list(data.get("workspaces", []))

    async def get_ticket_tree(
        self,
        *,
        repo: str | None = None,
        state: Literal["open", "closed", "all"] = "open",
        mode: Literal["hierarchy", "dependencies"] = "hierarchy",
        limit: int = 80,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"state": state, "mode": mode, "limit": limit}
        if repo:
            params["repo"] = repo
        return await self._request("GET", "/api/github/ticket-tree", params=params)

    async def check_pr_readiness(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/api/decisions/readiness/pr", json_body=payload)

    async def check_work_item_readiness(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/api/decisions/readiness/work-item", json_body=payload)

    async def _require_writes_enabled(self) -> None:
        status = await self._request("GET", "/api/mcp/status")
        if status.get("writes_paused"):
            raise FugueError(
                "External MCP writes are currently paused by the operator in the UI "
                "(read-only mode)."
            )

    async def start_run(self, payload: dict[str, Any]) -> dict[str, Any]:
        await self._require_writes_enabled()
        res = await self._request("POST", "/api/sessions", json_body=payload)
        log = await self._request(
            "GET", "/api/events/log", params={"channel": "global", "limit": 1}
        )
        return {"session": res.get("session"), "latest_seq": log.get("latest_seq", 0)}

    async def list_runs(
        self, *, active_only: bool = False, repo: str | None = None, limit: int = 50
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit}
        if repo:
            params["repo"] = repo
        res = await self._request("GET", "/api/sessions", params=params)
        runs = list(res.get("sessions", []))
        if active_only:
            runs = [
                r for r in runs if str(r.get("status")) in ("queued", "running", "waiting", "held")
            ]
        log = await self._request(
            "GET", "/api/events/log", params={"channel": "global", "limit": 1}
        )
        return {"runs": runs, "count": len(runs), "latest_seq": log.get("latest_seq", 0)}

    async def get_run(self, session_id: str) -> dict[str, Any]:
        res = await self._request("GET", f"/api/sessions/{session_id}")
        return {
            "session": res.get("session"),
            "event_count": len(res.get("events", [])),
            "questions": res.get("questions", []),
        }

    async def wait_events(
        self,
        *,
        channel: str = "global",
        after_seq: int = 0,
        timeout_sec: float = 20.0,
        max_events: int = 50,
    ) -> dict[str, Any]:
        return await self._request(
            "GET",
            "/api/events/wait",
            params={
                "channel": channel,
                "after_seq": after_seq,
                "timeout_sec": timeout_sec,
                "max_events": max_events,
            },
            timeout=max(10.0, timeout_sec + 10.0),
        )

    async def read_transcript(
        self,
        session_id: str,
        *,
        role: str | None = None,
        include_tools: bool = False,
        tail: int = 50,
    ) -> dict[str, Any]:
        res = await self._request("GET", f"/api/sessions/{session_id}")
        events = list(res.get("events", []))
        grouped: dict[str, dict[str, Any]] = {}
        current_stage = "flow"
        for ev in events:
            payload = ev.get("payload") or {}
            kind = str(ev.get("kind") or "")
            if kind == "step_started" and payload.get("step"):
                current_stage = str(payload["step"])
            ev_role = str(payload.get("agent") or payload.get("thread") or "engine")
            if role and ev_role.casefold() != role.casefold():
                continue
            key = f"{ev_role}::{current_stage}"
            bucket = grouped.setdefault(
                key,
                {
                    "role": ev_role,
                    "stage": current_stage,
                    "final_result": "",
                    "tool_event_count": 0,
                    "tool_events": [],
                },
            )
            if kind in ("output", "conversation_output", "conversation_reply"):
                text = str(payload.get("text") or "").strip()
                if text:
                    bucket["final_result"] = text
            elif kind in ("part_started", "part_finished", "step_finished", "step_failed"):
                bucket["tool_event_count"] += 1
                if include_tools:
                    bucket["tool_events"].append(
                        {
                            "seq": ev.get("seq"),
                            "kind": kind,
                            "detail": str(
                                payload.get("detail")
                                or payload.get("message")
                                or payload.get("part")
                                or kind
                            ),
                            "created_at": ev.get("created_at"),
                        }
                    )
        transcripts = list(grouped.values())[-max(1, tail) :]
        for tr in transcripts:
            if not include_tools:
                tr.pop("tool_events", None)
        return {"session_id": session_id, "transcripts": transcripts}

    async def get_diff(self, session_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/api/sessions/{session_id}/diff")

    async def list_decisions(
        self, *, unresolved_only: bool = True, session_id: str | None = None
    ) -> dict[str, Any]:
        dec_params: dict[str, Any] = {"unresolved_only": unresolved_only}
        if session_id:
            dec_params["run_id"] = session_id
        decs = await self._request("GET", "/api/decisions", params=dec_params)
        qs = await self._request(
            "GET", "/api/questions", params={"unresolved_only": unresolved_only}
        )
        questions = list(qs.get("questions", []))
        if session_id:
            questions = [q for q in questions if q.get("session_id") == session_id]
        return {
            "decisions": [{"source": "decision", **d} for d in decs.get("decisions", [])],
            "questions": [{"source": "question", **q} for q in questions],
            "total": len(decs.get("decisions", [])) + len(questions),
            "latest_seq": decs.get("latest_seq", 0),
        }

    async def answer_decision(
        self,
        *,
        decision_id: str,
        choice: str,
        source: Literal["auto", "decision", "question"] = "auto",
        session_id: str | None = None,
        expected_head_sha: str | None = None,
        typed_message: bool = False,
        actor: str = DEFAULT_MCP_ACTOR,
    ) -> dict[str, Any]:
        await self._require_writes_enabled()
        if source in ("auto", "decision"):
            try:
                res = await self._request(
                    "POST",
                    f"/api/decisions/{decision_id}/resolve",
                    json_body={
                        "choice": choice,
                        "expected_head_sha": expected_head_sha or None,
                        "actor": actor,
                    },
                )
                return {"source": "decision", "actor": actor, **res}
            except FugueError:
                if source == "decision":
                    raise

        target_sid = session_id or ""
        if not target_sid:
            qs = await self._request("GET", "/api/questions", params={"unresolved_only": True})
            for q in qs.get("questions", []):
                if q.get("question_id") == decision_id:
                    target_sid = str(q.get("session_id") or "")
                    break
        if not target_sid:
            raise FugueError(f"Pending decision or question {decision_id!r} not found.")
        res = await self._request(
            "POST",
            f"/api/sessions/{target_sid}/questions/{decision_id}/answer",
            json_body={"values": [choice], "typed_message": typed_message},
        )
        return {
            "source": "question",
            "actor": actor,
            "session_id": target_sid,
            "question_id": decision_id,
            "choice": choice,
            **res,
        }

    async def steer_run(
        self,
        session_id: str,
        *,
        message: str,
        thread: str = "implementer",
        file: str | None = None,
        line: int | None = None,
    ) -> dict[str, Any]:
        await self._require_writes_enabled()
        if file and line and line > 0:
            return await self._request(
                "POST",
                f"/api/sessions/{session_id}/review-comments",
                json_body={"file": file, "line": line, "body": message},
            )
        return await self._request(
            "POST",
            f"/api/sessions/{session_id}/threads/message",
            json_body={"thread": thread, "text": message},
        )

    async def stop_run(self, session_id: str) -> dict[str, Any]:
        await self._require_writes_enabled()
        return await self._request("POST", f"/api/sessions/{session_id}/stop")

    async def stop_all(self) -> dict[str, Any]:
        await self._require_writes_enabled()
        return await self._request("POST", "/api/decisions/stop-all")


def create_fugue_mcp_server(
    control: FugueControlPlane,
    *,
    actor: str = DEFAULT_MCP_ACTOR,
) -> MCPServer:
    """Create the Fugue MCPServer exposing orchestration tools and live resources."""
    mcp = MCPServer(
        name="fugue-orchestrator",
        title="Fugue Personal Orchestrator MCP",
        instructions=(
            "Control and follow Fugue ticket-to-delivery runs across repositories. "
            "Use `fugue_ticket_tree` to inspect parent/sub-issue hierarchies and blockers, "
            "`fugue_start_run` to launch a workflow, `fugue_wait_events` with `after_seq` to "
            "follow progress without polling spam, `fugue_list_decisions` and "
            "`fugue_answer_decision` to resolve Questions, solution selections, permission "
            "prompts, and SHA-bound merge approvals, and `fugue_stop_run` / `fugue_stop_all` "
            "to halt execution at any time."
        ),
    )

    # ----- Discovery & Planning Tools -----

    @mcp.tool()
    async def fugue_list_workspaces() -> dict[str, Any]:
        """List registered local Git repositories, current branches, and active worktrees."""
        workspaces = await control.list_workspaces()
        return {"workspaces": workspaces, "count": len(workspaces)}

    @mcp.tool()
    async def fugue_ticket_tree(
        repo: str = "",
        state: Literal["open", "closed", "all"] = "open",
        mode: Literal["hierarchy", "dependencies"] = "hierarchy",
        limit: int = 80,
    ) -> dict[str, Any]:
        """Fetch GitHub work items arranged as a dependency & parent/sub-issue tree."""
        return await control.get_ticket_tree(
            repo=repo or None,
            state=state,
            mode=mode,
            limit=limit,
        )

    @mcp.tool()
    async def fugue_check_pr_readiness(
        pr_number: int,
        base_branch: str,
        expected_base_branch: str,
        head_sha: str,
        state: str = "open",
        draft: bool = False,
        mergeable: bool | None = True,
        failed_checks: list[str] | None = None,
        blocking_findings: int = 0,
    ) -> dict[str, Any]:
        """Evaluate pull request merge-readiness using `fugue.core.decisions` rules."""
        return await control.check_pr_readiness(
            {
                "pr_number": pr_number,
                "base_branch": base_branch,
                "expected_base_branch": expected_base_branch,
                "head_sha": head_sha,
                "state": state,
                "draft": draft,
                "mergeable": mergeable,
                "failed_checks": list(failed_checks or []),
                "blocking_findings": blocking_findings,
            }
        )

    @mcp.tool()
    async def fugue_check_work_item_readiness(
        ticket_number: int,
        size: Literal["XS", "S", "M", "L"],
        state: str = "open",
        open_blockers: list[int] | None = None,
        has_solution_selection: bool = False,
    ) -> dict[str, Any]:
        """Evaluate work-item implementation readiness using `fugue.core.decisions` rules."""
        return await control.check_work_item_readiness(
            {
                "ticket_number": ticket_number,
                "size": size,
                "state": state,
                "open_blockers": list(open_blockers or []),
                "has_solution_selection": has_solution_selection,
            }
        )

    # ----- Execution & Cursor-Based Following Tools -----

    @mcp.tool()
    async def fugue_start_run(
        repo: str,
        ticket_number: int,
        kind: Literal["logic", "unit", "run", "question", "delivery"] = "logic",
        ticket_title: str = "",
        issue_type: str = "",
        auto: bool = False,
        simulation: bool = False,
    ) -> dict[str, Any]:
        """Launch a Fugue workflow session and return its `session` plus current `latest_seq`."""
        try:
            return await control.start_run(
                {
                    "kind": SessionKind(kind).value,
                    "repo": repo,
                    "ticket_number": ticket_number,
                    "ticket_title": ticket_title,
                    "issue_type": issue_type,
                    "auto": auto,
                    "simulation": simulation,
                    "launched_by": actor,
                }
            )
        except FugueError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool()
    async def fugue_list_runs(
        active_only: bool = False,
        repo: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        """List Fugue workflow sessions across repositories with the latest global event cursor."""
        return await control.list_runs(active_only=active_only, repo=repo or None, limit=limit)

    @mcp.tool()
    async def fugue_get_run(session_id: str) -> dict[str, Any]:
        """Inspect one run's live stage progress, branch, PR number, errors, and open decisions."""
        return await control.get_run(session_id)

    @mcp.tool()
    async def fugue_wait_events(
        after_seq: int = 0,
        session_id: str = "",
        timeout_sec: float = 20.0,
        max_events: int = 50,
    ) -> dict[str, Any]:
        """Wait for new sequence-numbered events from SQLite + live bus without missing bursts.

        Pass `next_seq` from the previous call into `after_seq` to follow a run continuously.
        Leave `session_id` empty to follow the global fleet stream (`channel="global"`).
        """
        channel = f"session:{session_id}" if session_id.strip() else "global"
        return await control.wait_events(
            channel=channel,
            after_seq=after_seq,
            timeout_sec=timeout_sec,
            max_events=max_events,
        )

    @mcp.tool()
    async def fugue_read_transcript(
        session_id: str,
        role: str = "",
        include_tools: bool = False,
        tail: int = 50,
    ) -> dict[str, Any]:
        """Read session transcripts with each role's final result pinned on top."""
        return await control.read_transcript(
            session_id,
            role=role or None,
            include_tools=include_tools,
            tail=tail,
        )

    @mcp.tool()
    async def fugue_get_diff(session_id: str) -> dict[str, Any]:
        """Inspect the session worktree's real Git diff plus recorded findings and comments."""
        return await control.get_diff(session_id)

    # ----- Decisions, Steering & Stop Tools -----

    @mcp.tool()
    async def fugue_list_decisions(
        unresolved_only: bool = True,
        session_id: str = "",
    ) -> dict[str, Any]:
        """List pending or historical decisions and flow questions from the Decision Inbox."""
        return await control.list_decisions(
            unresolved_only=unresolved_only,
            session_id=session_id or None,
        )

    @mcp.tool()
    async def fugue_answer_decision(
        decision_id: str,
        choice: str,
        source: Literal["auto", "decision", "question"] = "auto",
        session_id: str = "",
        expected_head_sha: str = "",
        typed_message: bool = False,
    ) -> dict[str, Any]:
        """Resolve any pending decision or flow question (including SHA-bound merge approvals).

        Enforces `fugue.core.decisions` readiness and exact head-SHA binding on merge approvals.
        """
        try:
            return await control.answer_decision(
                decision_id=decision_id,
                choice=choice,
                source=source,
                session_id=session_id or None,
                expected_head_sha=expected_head_sha or None,
                typed_message=typed_message,
                actor=actor,
            )
        except FugueError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool()
    async def fugue_steer_run(
        session_id: str,
        message: str,
        thread: str = "implementer",
        file: str = "",
        line: int = 0,
    ) -> dict[str, Any]:
        """Send steering feedback to an active agent thread or post an inline review comment."""
        try:
            return await control.steer_run(
                session_id,
                message=message,
                thread=thread,
                file=file or None,
                line=line if line > 0 else None,
            )
        except FugueError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool()
    async def fugue_stop_run(session_id: str) -> dict[str, Any]:
        """Immediately stop one active Fugue workflow session."""
        try:
            return await control.stop_run(session_id)
        except FugueError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool()
    async def fugue_stop_all() -> dict[str, Any]:
        """Immediately halt all active Fugue workflow sessions."""
        try:
            return await control.stop_all()
        except FugueError as exc:
            raise ToolError(str(exc)) from exc

    # ----- Live Read-Only MCP Resources -----

    @mcp.resource("fugue://fleet")
    async def resource_fleet() -> str:
        """Live JSON snapshot of active runs, workspaces, and the latest event sequence."""
        runs = await control.list_runs(active_only=False, limit=50)
        workspaces = await control.list_workspaces()
        return json.dumps({"workspaces": workspaces, **runs}, ensure_ascii=False, indent=2)

    @mcp.resource("fugue://decisions/open")
    async def resource_open_decisions() -> str:
        """Live JSON snapshot of all unresolved decisions and flow questions."""
        data = await control.list_decisions(unresolved_only=True)
        return json.dumps(data, ensure_ascii=False, indent=2)

    @mcp.resource("fugue://runs/{session_id}")
    async def resource_run(session_id: str) -> str:
        """Live JSON snapshot of one Fugue run."""
        data = await control.get_run(session_id)
        return json.dumps(data, ensure_ascii=False, indent=2)

    @mcp.resource("fugue://github/tree/{owner}/{repo}")
    async def resource_github_tree(owner: str, repo: str) -> str:
        """Live GitHub parent/sub-issue and dependency tree for a repository."""
        data = await control.get_ticket_tree(repo=f"{owner}/{repo}", state="open", mode="hierarchy")
        return json.dumps(data, ensure_ascii=False, indent=2)

    return mcp
