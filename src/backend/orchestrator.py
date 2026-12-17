"""Global Fugue Orchestrator — the operator's JARVIS command nexus across all repos & sessions."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from backend.database import WebStore
from backend.event_bus import EventBus
from backend.github_global import GlobalGithubService
from backend.models import (
    AnswerQuestionRequest,
    LaunchSessionRequest,
    OrchestratorMessageRecord,
    OrchestratorToolCall,
    SessionKind,
    utc_now_iso,
)
from backend.session_manager import SessionManager
from fugue.configfiles import ConfigFiles, Scope
from fugue.core.agents.claude import ClaudeAdapter
from fugue.core.agents.codex import CodexAdapter
from fugue.core.agents.conversation import ConversationThread
from fugue.core.agents.job import Access, Job
from fugue.core.agents.prompts import Role
from fugue.core.agents.tools import Tool
from fugue.core.reporting import (
    ConversationEnded,
    ConversationEvent,
    ConversationOutput,
    ConversationReply,
)
from fugue.core.settings import Settings
from fugue.errors import AgentError, FugueError


class _OrchestratorReporter:
    """Streams live `ConversationThread` events from the Orchestrator into SQLite & WebSockets."""

    def __init__(self, store: WebStore, bus: EventBus) -> None:
        self._store = store
        self._bus = bus

    async def report(self, event: ConversationEvent) -> None:
        if isinstance(event, ConversationOutput):
            if event.tool is not None:
                tool_call = OrchestratorToolCall(
                    title=event.tool.title,
                    input=event.tool.input,
                    result=event.tool.result,
                )
                msg = OrchestratorMessageRecord(
                    id=uuid4().hex[:12],
                    role="tool",
                    content=event.text,
                    tool=tool_call,
                    created_at=utc_now_iso(),
                )
                await self._store.append_orchestrator_message(msg)
                await self._bus.publish(
                    "orchestrator",
                    {"type": "orchestrator_message", "message": msg.model_dump(mode="json")},
                )
            else:
                await self._bus.publish(
                    "orchestrator",
                    {"type": "orchestrator_delta", "text": event.text},
                )
        elif isinstance(event, ConversationReply):
            text = event.text + ("\n\n[Interrupted]" if event.interrupted else "")
            if text.strip():
                msg = OrchestratorMessageRecord(
                    id=uuid4().hex[:12],
                    role="assistant",
                    content=text,
                    created_at=utc_now_iso(),
                )
                await self._store.append_orchestrator_message(msg)
                await self._bus.publish(
                    "orchestrator",
                    {"type": "orchestrator_message", "message": msg.model_dump(mode="json")},
                )
            await self._bus.publish("orchestrator", {"type": "orchestrator_idle"})
        elif isinstance(event, ConversationEnded):
            if event.error:
                msg = OrchestratorMessageRecord(
                    id=uuid4().hex[:12],
                    role="system",
                    content=f"Orchestrator agent session ended: {event.error}",
                    created_at=utc_now_iso(),
                )
                await self._store.append_orchestrator_message(msg)
                await self._bus.publish(
                    "orchestrator",
                    {"type": "orchestrator_message", "message": msg.model_dump(mode="json")},
                )
            await self._bus.publish("orchestrator", {"type": "orchestrator_idle"})


class OrchestratorService:
    """Global orchestrator with tool access to sessions, GitHub, worktrees, and config."""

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
        self._thread: ConversationThread | None = None
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()
        self._reporter = _OrchestratorReporter(store, bus)

    def tools(self) -> tuple[Tool, ...]:
        """The full MCP tool surface exposed to the Fugue Orchestrator agent."""
        no_args: dict[str, Any] = {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        }
        return (
            Tool(
                "list_active_sessions",
                "List all Fugue sessions across all repos (M analyses, S/XS units, full runs, "
                "questions) with live step, active/held agents, and pending decisions.",
                no_args,
                self._tool_list_sessions,
                read_only=True,
            ),
            Tool(
                "read_session_state",
                "Inspect one session in detail: checklist, pending questions, worktree, PR, "
                "and latest events.",
                {
                    "type": "object",
                    "properties": {"session_id": {"type": "string"}},
                    "required": ["session_id"],
                },
                self._tool_read_session,
                read_only=True,
            ),
            Tool(
                "read_session_agent_log",
                "Read live output lines written by a specific agent inside any session.",
                {
                    "type": "object",
                    "properties": {
                        "session_id": {"type": "string"},
                        "agent": {"type": "string"},
                        "limit": {"type": "integer", "default": 60},
                    },
                    "required": ["session_id", "agent"],
                },
                self._tool_read_agent_log,
                read_only=True,
            ),
            Tool(
                "launch_session",
                "Launch a Fugue workflow session for a ticket in any registered repository "
                "(kind: logic, unit, run, question, delivery).",
                {
                    "type": "object",
                    "properties": {
                        "kind": {
                            "type": "string",
                            "enum": ["logic", "unit", "run", "question", "delivery"],
                        },
                        "repo": {"type": "string", "description": "owner/repo"},
                        "ticket_number": {"type": "integer"},
                        "auto": {"type": "boolean", "default": False},
                        "simulation": {"type": "boolean", "default": False},
                    },
                    "required": ["kind", "repo", "ticket_number"],
                },
                self._tool_launch_session,
            ),
            Tool(
                "send_to_session_agent",
                "Send a steering message to a running session's conversation or work agent "
                "(e.g. conversation, implementer, reviewer, plan).",
                {
                    "type": "object",
                    "properties": {
                        "session_id": {"type": "string"},
                        "thread": {"type": "string", "default": "conversation"},
                        "text": {"type": "string"},
                    },
                    "required": ["session_id", "text"],
                },
                self._tool_send_to_session,
            ),
            Tool(
                "list_pending_questions",
                "List all unresolved questions and decisions waiting across every running session.",
                no_args,
                self._tool_list_questions,
                read_only=True,
            ),
            Tool(
                "answer_session_question",
                "Submit an answer to a pending question in a session "
                "(only when explicitly instructed by the operator).",
                {
                    "type": "object",
                    "properties": {
                        "session_id": {"type": "string"},
                        "question_id": {"type": "string"},
                        "values": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["session_id", "question_id", "values"],
                },
                self._tool_answer_question,
            ),
            Tool(
                "github_list_repos",
                "List all accessible GitHub repos and whether each has a local workspace.",
                no_args,
                self._tool_github_repos,
                read_only=True,
            ),
            Tool(
                "github_list_projects",
                "List all GitHub Projects (v2) belonging to the operator and their organizations.",
                no_args,
                self._tool_github_projects,
                read_only=True,
            ),
            Tool(
                "github_list_project_items",
                "List issues and project field values (Status, Size, Priority) on a specific "
                "GitHub Project v2 by its GraphQL node id.",
                {
                    "type": "object",
                    "properties": {"project_id": {"type": "string"}},
                    "required": ["project_id"],
                },
                self._tool_github_project_items,
                read_only=True,
            ),
            Tool(
                "github_list_tickets",
                "List open or closed GitHub tickets for a specific repo (`owner/repo`) "
                "or globally across all accessible repos.",
                {
                    "type": "object",
                    "properties": {
                        "repo": {"type": "string"},
                        "state": {
                            "type": "string",
                            "enum": ["open", "closed", "all"],
                            "default": "open",
                        },
                        "search": {"type": "string", "default": ""},
                        "limit": {"type": "integer", "default": 30},
                    },
                },
                self._tool_github_tickets,
                read_only=True,
            ),
            Tool(
                "github_get_ticket",
                "Read full details, comments, and sub-issues of a GitHub ticket in any repo.",
                {
                    "type": "object",
                    "properties": {
                        "repo": {"type": "string"},
                        "number": {"type": "integer"},
                    },
                    "required": ["repo", "number"],
                },
                self._tool_github_get_ticket,
                read_only=True,
            ),
            Tool(
                "github_list_pulls",
                "List open pull requests in a specific repo or globally across all repos.",
                {
                    "type": "object",
                    "properties": {"repo": {"type": "string"}},
                },
                self._tool_github_pulls,
                read_only=True,
            ),
            Tool(
                "list_workspaces_and_worktrees",
                "List all registered local repository checkouts and their active Git worktrees.",
                no_args,
                self._tool_workspaces,
                read_only=True,
            ),
            Tool(
                "list_historical_runs",
                "List recent historical `.fugue/runs/*.jsonl` records across local workspaces.",
                no_args,
                self._tool_historical_runs,
                read_only=True,
            ),
            Tool(
                "get_fugue_settings",
                "Read current Fugue Core settings (github, work, agents, experiment).",
                {
                    "type": "object",
                    "properties": {"workspace_path": {"type": "string"}},
                },
                self._tool_get_settings,
                read_only=True,
            ),
        )

    async def send(
        self, text: str, *, mode_override: str | None = None
    ) -> OrchestratorMessageRecord:
        user_msg = OrchestratorMessageRecord(
            id=uuid4().hex[:12],
            role="user",
            content=text,
            created_at=utc_now_iso(),
        )
        await self._store.append_orchestrator_message(user_msg)
        await self._bus.publish(
            "orchestrator",
            {"type": "orchestrator_message", "message": user_msg.model_dump(mode="json")},
        )

        prefs = await self._store.get_preferences()
        mode = mode_override or prefs.orchestrator_mode

        # Instant slash commands always execute cleanly through local tactical dispatcher
        if text.strip().startswith("/") or mode == "local":
            self._spawn(self._run_local_dispatch(text))
            return user_msg

        self._spawn(self._run_agent_turn(text, allow_fallback=(mode == "auto")))
        return user_msg

    def _spawn(self, coro: Any) -> None:
        task: asyncio.Task[None] = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def interrupt(self) -> None:
        if self._thread is not None and not self._thread.ended:
            await self._thread.interrupt()

    async def reset(self) -> None:
        async with self._lock:
            if self._thread is not None and not self._thread.ended:
                await self._thread.end()
            self._thread = None
        await self._store.clear_orchestrator_messages()
        await self._bus.publish("orchestrator", {"type": "orchestrator_cleared"})

    async def _run_agent_turn(self, text: str, *, allow_fallback: bool) -> None:
        await self._bus.publish("orchestrator", {"type": "orchestrator_thinking"})
        try:
            thread = await self._ensure_thread()
            await thread.send(text)
        except Exception as exc:
            if allow_fallback:
                await self._run_local_dispatch(
                    text,
                    fallback_note=(
                        f"Live AI adapter unavailable ({exc}); "
                        "executed directly via Orchestrator local tool bridge."
                    ),
                )
            else:
                msg = OrchestratorMessageRecord(
                    id=uuid4().hex[:12],
                    role="system",
                    content=f"Orchestrator agent error: {exc}",
                    created_at=utc_now_iso(),
                )
                await self._store.append_orchestrator_message(msg)
                await self._bus.publish(
                    "orchestrator",
                    {"type": "orchestrator_message", "message": msg.model_dump(mode="json")},
                )
                await self._bus.publish("orchestrator", {"type": "orchestrator_idle"})

    async def _ensure_thread(self) -> ConversationThread:
        async with self._lock:
            if self._thread is not None and not self._thread.ended:
                return self._thread
            prefs = await self._store.get_preferences()
            workspaces = await self._store.list_workspaces()
            cwd = Path(workspaces[0].path) if workspaces else Path.cwd()
            adapter = CodexAdapter() if prefs.orchestrator_provider == "codex" else ClaudeAdapter()
            instructions = (
                f"{prefs.orchestrator_system_prompt}\n\n"
                "You have live MCP tools to inspect and control EVERY Fugue session, EVERY "
                "GitHub repository, Project v2, ticket, worktree, and setting. "
                "Always call tools to verify live state instead of guessing. Keep replies crisp, "
                "structured in Markdown, and highlight actionable decisions."
            )
            job = Job(
                role=Role.CONVERSATION,
                name="fugue-orchestrator",
                instructions=instructions,
                input="",
                cwd=cwd,
                access=Access.READ_TOOLS,
                tools=self.tools(),
            )
            try:
                self._thread = await ConversationThread.open(
                    adapter, job, self._reporter, recover=True
                )
            except Exception as exc:
                raise AgentError(str(exc)) from exc
            return self._thread

    # ----- Built-in tactical local dispatcher (works with zero external LLM dependency) -----

    async def _run_local_dispatch(self, text: str, *, fallback_note: str = "") -> None:
        await self._bus.publish("orchestrator", {"type": "orchestrator_thinking"})
        cleaned = text.strip()
        lower = cleaned.lower()

        async def record_tool(title: str, inp: str, result: str) -> None:
            tool_msg = OrchestratorMessageRecord(
                id=uuid4().hex[:12],
                role="tool",
                content=title,
                tool=OrchestratorToolCall(title=title, input=inp, result=result[:2400]),
                created_at=utc_now_iso(),
            )
            await self._store.append_orchestrator_message(tool_msg)
            await self._bus.publish(
                "orchestrator",
                {"type": "orchestrator_message", "message": tool_msg.model_dump(mode="json")},
            )

        try:
            reply = await self._dispatch_intent(cleaned, lower, record_tool)
        except Exception as exc:
            reply = f"Encountered an error while executing tactical command: `{exc}`"

        if fallback_note:
            reply = f"> *{fallback_note}*\n\n{reply}"

        assistant_msg = OrchestratorMessageRecord(
            id=uuid4().hex[:12],
            role="assistant",
            content=reply,
            created_at=utc_now_iso(),
        )
        await self._store.append_orchestrator_message(assistant_msg)
        await self._bus.publish(
            "orchestrator",
            {"type": "orchestrator_message", "message": assistant_msg.model_dump(mode="json")},
        )
        await self._bus.publish("orchestrator", {"type": "orchestrator_idle"})

    async def _dispatch_intent(self, cleaned: str, lower: str, record_tool: Any) -> str:
        if lower in ("/help", "help"):
            return (
                "### FUGUE Orchestrator Command Matrix\n"
                "- `/status` or `brief me` — Fleet telemetry, active agents & pending decisions\n"
                "- `/repos` — List all accessible GitHub repositories & local checkout status\n"
                "- `/projects` — List all GitHub Projects v2 across your account and orgs\n"
                "- `/tickets [owner/repo]` — List open tickets globally or for one repo\n"
                "- `/prs [owner/repo]` — List open pull requests\n"
                "- `/decisions` — List all pending questions/approvals waiting across sessions\n"
                "- `/worktrees` — Inspect Git worktrees across all local workspaces\n"
                "- `/analyze <repo> <n1,n2,...> [--sim]` — Launch parallel M-ticket analyses\n"
                "- `/unit <repo> <number> [--sim]` — Launch S/XS unit workbench session\n"
                "- `/run <repo> <number> [--sim]` — Launch Full M Batch Run"
            )

        # Launch M analysis: /analyze owner/repo 402,410 [--sim]
        if lower.startswith("/analyze") or lower.startswith("/unit") or lower.startswith("/run"):
            sim = "--sim" in lower or "sim" in lower.split()
            parts = [p for p in cleaned.split() if p not in ("--sim", "sim")]
            cmd = parts[0].lower()
            kind = (
                SessionKind.LOGIC
                if cmd == "/analyze"
                else (SessionKind.UNIT if cmd == "/unit" else SessionKind.RUN)
            )
            if len(parts) < 3:
                return f"Usage: `{cmd} <owner/repo> <ticket_number[,ticket_number2]> [--sim]`"
            repo = parts[1]
            nums = [int(n) for n in re.findall(r"\d+", " ".join(parts[2:]))]
            if not nums:
                return f"No ticket numbers parsed from `{' '.join(parts[2:])}`."
            prefs = await self._store.get_preferences()
            use_sim = sim or prefs.default_simulation_mode
            launched: list[str] = []
            for num in nums:
                res = await self._tool_launch_session(
                    {
                        "kind": kind.value,
                        "repo": repo,
                        "ticket_number": num,
                        "simulation": use_sim,
                        "auto": prefs.default_auto_approve,
                    }
                )
                await record_tool(
                    f"launch_session({kind.value}, {repo}#{num})",
                    json.dumps({"kind": kind.value, "repo": repo, "ticket": num, "sim": use_sim}),
                    res,
                )
                data = json.loads(res)
                if "error" in data:
                    launched.append(f"- **#{num}**: failed — {data['error']}")
                else:
                    launched.append(
                        f"- **{repo}#{num}** -> session `{data['id']}` (`{data['status']}`)"
                    )
            return f"### Launched {kind.value.upper()} session(s)\n" + "\n".join(launched)

        if lower.startswith("/repos") or "repositor" in lower:
            res = await self._tool_github_repos({})
            await record_tool("github_list_repos", "{}", res)
            data = json.loads(res)
            if "error" in data:
                return f"GitHub repositories unavailable: `{data['error']}`"
            repos = data.get("repos", [])
            lines = [
                f"- **{r['slug']}** ({r['default_branch']}) — {r['open_issues_count']} open issues "
                + (
                    f"[local: `{r['local_workspace']['path']}`]"
                    if r.get("local_workspace")
                    else "[remote only]"
                )
                for r in repos[:20]
            ]
            return f"### Accessible GitHub Repositories ({len(repos)})\n" + (
                "\n".join(lines) or "_None found._"
            )

        if lower.startswith("/projects") or ("project" in lower and "ticket" not in lower):
            res = await self._tool_github_projects({})
            await record_tool("github_list_projects", "{}", res)
            data = json.loads(res)
            if "error" in data:
                return f"GitHub Projects v2 unavailable: `{data['error']}`"
            projects = data.get("projects", [])
            lines = [
                f"- **#{p['number']} {p['title']}** (`{p['owner']}`) — {p['item_count']} items"
                for p in projects[:20]
            ]
            return f"### GitHub Projects v2 ({len(projects)})\n" + (
                "\n".join(lines) or "_No projects found._"
            )

        if lower.startswith("/tickets") or "ticket" in lower or "issue" in lower:
            parts = cleaned.split()
            repo_arg = parts[1] if len(parts) > 1 and "/" in parts[1] else ""
            args: dict[str, Any] = {"limit": 20}
            if repo_arg:
                args["repo"] = repo_arg
            res = await self._tool_github_tickets(args)
            await record_tool("github_list_tickets", json.dumps(args), res)
            data = json.loads(res)
            if "error" in data:
                return f"Tickets unavailable: `{data['error']}`"
            tickets = data.get("tickets", [])
            lines = [
                f"- **{t['repo']}#{t['number']}** [{t['issue_type'] or 'Issue'}] {t['title']}"
                for t in tickets[:20]
            ]
            return f"### Open Tickets ({len(tickets)})\n" + (
                "\n".join(lines) or "_No matching open tickets._"
            )

        if lower.startswith("/prs") or "pull request" in lower:
            parts = cleaned.split()
            repo_arg = parts[1] if len(parts) > 1 and "/" in parts[1] else ""
            args = {"repo": repo_arg} if repo_arg else {}
            res = await self._tool_github_pulls(args)
            await record_tool("github_list_pulls", json.dumps(args), res)
            data = json.loads(res)
            if "error" in data:
                return f"Pull requests unavailable: `{data['error']}`"
            pulls = data.get("pulls", [])
            lines = [
                f"- **{p['repo']}#{p['number']}** {p['title']} (`{p['state']}`)" for p in pulls[:20]
            ]
            return f"### Open Pull Requests ({len(pulls)})\n" + (
                "\n".join(lines) or "_No open pull requests._"
            )

        if lower.startswith("/decisions") or "decision" in lower or "pending" in lower:
            res = await self._tool_list_questions({})
            await record_tool("list_pending_questions", "{}", res)
            data = json.loads(res)
            qs = data.get("questions", [])
            if not qs:
                return "All clear — **0 pending decisions** across all active sessions."
            lines = [
                f"- `{q['session_id']}` [{q['kind'].upper()}] **{q['text']}** "
                f"(options: {', '.join(q['options']) or 'free text'})"
                for q in qs
            ]
            return f"### Pending Operator Decisions ({len(qs)})\n" + "\n".join(lines)

        if lower.startswith("/worktrees") or "worktree" in lower:
            res = await self._tool_workspaces({})
            await record_tool("list_workspaces_and_worktrees", "{}", res)
            data = json.loads(res)
            blocks: list[str] = []
            for ws in data.get("workspaces", []):
                wts = ", ".join(f"`{w['branch'] or w['name']}`" for w in ws.get("worktrees", []))
                blocks.append(f"- **{ws['slug']}** (`{ws['path']}`): {wts or 'main only'}")
            return "### Local Workspaces & Worktrees\n" + (
                "\n".join(blocks) or "_No workspaces registered._"
            )

        # Default: full tactical briefing!
        sess_res = await self._tool_list_sessions({})
        await record_tool("list_active_sessions", "{}", sess_res)
        q_res = await self._tool_list_questions({})
        await record_tool("list_pending_questions", "{}", q_res)
        ws_res = await self._tool_workspaces({})
        await record_tool("list_workspaces_and_worktrees", "{}", ws_res)

        sessions = json.loads(sess_res).get("sessions", [])
        questions = json.loads(q_res).get("questions", [])
        workspaces = json.loads(ws_res).get("workspaces", [])
        running = [s for s in sessions if s["status"] in ("running", "waiting", "held", "queued")]

        lines = [
            "### FUGUE Tactical Briefing",
            f"- **Active Sessions**: {len(running)} running / {len(sessions)} total tracked",
            f"- **Pending Decisions**: {len(questions)} awaiting operator input",
            f"- **Registered Local Workspaces**: {len(workspaces)}",
        ]
        if running:
            lines.append("\n**Live Fleet:**")
            for s in running[:10]:
                step_label = s["step"] or "initializing"
                lines.append(
                    f"- `{s['id']}` **{s['repo']}#{s['ticket_number']}** "
                    f"[{s['kind'].upper()} · `{s['status']}`] — step: *{step_label}*"
                )
        if questions:
            lines.append("\n**Attention Required:**")
            for q in questions[:5]:
                lines.append(f"- `{q['session_id']}`: **{q['text']}**")
        lines.append(
            "\nType `/help` for direct tactical commands or ask in natural language "
            "when an AI provider CLI is active."
        )
        return "\n".join(lines)

    # ----- Tool implementations -----

    async def _tool_list_sessions(self, _: dict[str, Any]) -> str:
        sessions = await self._store.list_sessions(limit=60)
        return json.dumps(
            {"sessions": [s.model_dump(mode="json") for s in sessions]}, ensure_ascii=False
        )

    async def _tool_read_session(self, args: dict[str, Any]) -> str:
        sid = str(args.get("session_id", ""))
        session = await self._store.get_session(sid)
        if session is None:
            return json.dumps({"error": f"Session {sid!r} not found."})
        events = await self._store.list_events(sid, limit=60)
        questions = await self._store.list_questions(session_id=sid, unresolved_only=True)
        return json.dumps(
            {
                "session": session.model_dump(mode="json"),
                "pending_questions": [q.model_dump(mode="json") for q in questions],
                "recent_events": [e.model_dump(mode="json") for e in events[-25:]],
            },
            ensure_ascii=False,
        )

    async def _tool_read_agent_log(self, args: dict[str, Any]) -> str:
        sid = str(args.get("session_id", ""))
        agent = str(args.get("agent", ""))
        limit = int(args.get("limit", 60))
        res = await self._sessions.read_agent_log(sid, agent, limit=limit)
        return json.dumps(res, ensure_ascii=False)

    async def _tool_launch_session(self, args: dict[str, Any]) -> str:
        try:
            req = LaunchSessionRequest(
                kind=SessionKind(str(args["kind"])),
                repo=str(args["repo"]),
                ticket_number=int(args["ticket_number"]),
                auto=bool(args.get("auto", False)),
                simulation=bool(args.get("simulation", False)),
            )
            summary = await self._sessions.launch(req)
            return summary.model_dump_json()
        except Exception as exc:
            return json.dumps({"error": str(exc)})

    async def _tool_send_to_session(self, args: dict[str, Any]) -> str:
        try:
            res = await self._sessions.send_thread_message(
                str(args["session_id"]),
                thread_name=str(args.get("thread", "conversation")),
                text=str(args["text"]),
            )
            return json.dumps(res)
        except Exception as exc:
            return json.dumps({"error": str(exc)})

    async def _tool_list_questions(self, _: dict[str, Any]) -> str:
        qs = await self._store.list_questions(unresolved_only=True)
        return json.dumps(
            {"questions": [q.model_dump(mode="json") for q in qs]}, ensure_ascii=False
        )

    async def _tool_answer_question(self, args: dict[str, Any]) -> str:
        ok = await self._sessions.answer_question(
            str(args["session_id"]),
            str(args["question_id"]),
            AnswerQuestionRequest(values=[str(v) for v in args.get("values", [])]),
        )
        return json.dumps({"answered": ok})

    async def _tool_github_repos(self, _: dict[str, Any]) -> str:
        try:
            repos = await self._github.list_repos()
            return json.dumps(
                {"repos": [r.model_dump(mode="json") for r in repos]}, ensure_ascii=False
            )
        except FugueError as exc:
            return json.dumps({"error": str(exc)})

    async def _tool_github_projects(self, _: dict[str, Any]) -> str:
        try:
            projects = await self._github.list_projects()
            return json.dumps(
                {"projects": [p.model_dump(mode="json") for p in projects]}, ensure_ascii=False
            )
        except FugueError as exc:
            return json.dumps({"error": str(exc)})

    async def _tool_github_project_items(self, args: dict[str, Any]) -> str:
        try:
            items = await self._github.list_project_items(str(args["project_id"]))
            return json.dumps(
                {"items": [i.model_dump(mode="json") for i in items]}, ensure_ascii=False
            )
        except FugueError as exc:
            return json.dumps({"error": str(exc)})

    async def _tool_github_tickets(self, args: dict[str, Any]) -> str:
        try:
            tickets = await self._github.list_tickets(
                repo=args.get("repo") or None,
                state=args.get("state", "open"),
                search=str(args.get("search", "")),
                limit=int(args.get("limit", 30)),
            )
            return json.dumps(
                {"tickets": [t.model_dump(mode="json") for t in tickets]}, ensure_ascii=False
            )
        except FugueError as exc:
            return json.dumps({"error": str(exc)})

    async def _tool_github_get_ticket(self, args: dict[str, Any]) -> str:
        try:
            detail = await self._github.get_ticket_detail(str(args["repo"]), int(args["number"]))
            return json.dumps(detail, ensure_ascii=False)
        except FugueError as exc:
            return json.dumps({"error": str(exc)})

    async def _tool_github_pulls(self, args: dict[str, Any]) -> str:
        try:
            pulls = await self._github.list_pulls(repo=args.get("repo") or None)
            return json.dumps(
                {"pulls": [p.model_dump(mode="json") for p in pulls]}, ensure_ascii=False
            )
        except FugueError as exc:
            return json.dumps({"error": str(exc)})

    async def _tool_workspaces(self, _: dict[str, Any]) -> str:
        workspaces = await self._store.list_workspaces()
        items: list[dict[str, Any]] = []
        for ws in workspaces:
            wts = await self._github.list_worktrees(ws.path)
            entry = ws.model_dump(mode="json")
            entry["worktrees"] = wts
            items.append(entry)
        return json.dumps({"workspaces": items}, ensure_ascii=False)

    async def _tool_historical_runs(self, _: dict[str, Any]) -> str:
        runs = await self._sessions.list_historical_runs(limit=30)
        return json.dumps({"runs": [r.model_dump(mode="json") for r in runs]}, ensure_ascii=False)

    async def _tool_get_settings(self, args: dict[str, Any]) -> str:
        ws_path = args.get("workspace_path")
        files = ConfigFiles(Path(ws_path)) if ws_path else ConfigFiles()
        settings = Settings(files)
        return json.dumps(
            {
                "settings": [
                    {
                        "key": s.key,
                        "shown": s.shown,
                        "source": s.source,
                        "local_only": s.local_only,
                        "secret": s.secret,
                    }
                    for s in settings.all()
                ]
            },
            ensure_ascii=False,
        )


def parse_scope(name: str) -> Scope:
    return Scope(name)
