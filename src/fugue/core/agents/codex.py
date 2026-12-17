"""The Codex adapter: runs a job on the OpenAI Codex SDK, which drives the local Codex.

It uses the login Codex already has; Fugue never handles credentials. A job that must not change
anything runs in the read-only sandbox, and a custom step that may write in workspace-write (the
worktree). The implementation runs with full access, no sandbox: its commands have the network and
everything the developer's account has. Codex has no hook to refuse one command, so that it does
not push rests on its instructions and on Fugue's own checks of what it committed. The GitHub token
is left out of its commands' environment.
"""

import asyncio
import json
from contextlib import suppress
from typing import Any, cast

from openai_codex import (
    ApprovalMode,
    AsyncCodex,
    AsyncThread,
    AsyncTurnHandle,
    CodexConfig,
    CodexError,
    Sandbox,
)
from openai_codex._initialize_metadata import validate_initialize_metadata
from openai_codex.generated.v2_all import ConfigReadResponse
from openai_codex.models import (
    AgentMessageDeltaNotification,
    ItemCompletedNotification,
    ItemStartedNotification,
    TurnCompletedNotification,
)

from fugue.core.agents.adapter import AgentAdapter, AgentSession, Output, PendingReply, Reply
from fugue.core.agents.job import Access, Job
from fugue.core.agents.prompts import Role
from fugue.core.reporting import ToolAction
from fugue.errors import AgentError

_EXTERNAL_FEATURES = ("apps", "goals", "hooks", "plugins", "skill_mcp_dependency_install")
_TOOL_ITEMS = ("commandExecution", "fileChange", "mcpToolCall")


async def _start(codex: AsyncCodex) -> None:
    # The SDK's context entry couples process startup and the handshake. Wait for
    # the worker that can spawn the process before letting the caller close it.
    startup = asyncio.create_task(codex._client.start())
    try:
        await asyncio.shield(startup)
    except asyncio.CancelledError:
        await asyncio.gather(startup, return_exceptions=True)
        raise

    try:
        payload = await codex._client.initialize()
        codex._init = validate_initialize_metadata(payload)
        codex._initialized = True
    except Exception:
        await codex.close()
        raise


class CodexSession(AgentSession):
    def __init__(
        self, codex: AsyncCodex, thread: AsyncThread, job: Job, output: Output, sandbox: Sandbox
    ) -> None:
        super().__init__()
        self._codex = codex
        self._thread = thread
        self._job = job
        self._output = output
        self._sandbox = sandbox
        self._read_only_connected = False

    async def _send_read_only(self, message: str, pending: PendingReply) -> Reply:
        if not self._read_only_connected:
            await self._resume_read_only()
        return await self._send(message, pending)

    async def _resume_read_only(self) -> None:
        # Changing the turn sandbox only restricts commands. Resume in a fresh
        # runtime so tools from the work session cannot run outside that sandbox.
        cwd = str(self._job.cwd)
        try:
            config = await self._codex._client.request(
                "config/read", {"cwd": cwd}, response_model=ConfigReadResponse
            )
            configured = (config.config.model_extra or {}).get("mcp_servers", {})
            servers = {*configured, *(server.name for server in self._job.servers)}
            overrides = (
                *(f"features.{feature}=false" for feature in _EXTERNAL_FEATURES),
                'web_search="disabled"',
                *(
                    self._disabled_server(name, configured.get(name, {}))
                    for name in sorted(servers)
                ),
            )
            thread_id = self._thread.id
            await self._codex.close()
            replacement = AsyncCodex(CodexConfig(cwd=cwd, config_overrides=overrides))
            try:
                await _start(replacement)
                self._thread = await replacement.thread_resume(
                    thread_id,
                    approval_mode=ApprovalMode.deny_all,
                    cwd=cwd,
                    model=self._job.model,
                    sandbox=Sandbox.read_only,
                )
            except (asyncio.CancelledError, CodexError, OSError, RuntimeError):
                await replacement.close()
                raise
            self._codex = replacement
        except (CodexError, OSError, RuntimeError) as error:
            raise AgentError(
                f"the {self._job.name} agent could not resume read-only: {error}"
            ) from error
        self._sandbox = Sandbox.read_only
        self._read_only_connected = True

    @staticmethod
    def _disabled_server(name: str, configured: dict[str, Any]) -> str:
        # Codex validates CLI overrides before merging them. Supply a transport of the
        # same type without copying the real endpoint or command into the process arguments.
        transport = 'url="http://127.0.0.1:1"' if "url" in configured else 'command="/bin/false"'
        return f"mcp_servers.{name}={{{transport},enabled=false}}"

    async def _send(self, message: str, pending: PendingReply) -> Reply:
        sandbox: Sandbox | None = self._sandbox
        if self._job.role in (Role.CUSTOM, Role.RESOLVER) and sandbox is Sandbox.workspace_write:
            sandbox = None  # inherit the thread's network policy and writable roots
        try:
            turn = await self._thread.turn(
                message,
                approval_mode=ApprovalMode.deny_all,
                cwd=str(self._job.cwd),
                model=self._job.model,
                sandbox=sandbox,
            )
            pending.started(turn.interrupt)
            try:
                return await self._answer(turn, pending)
            except asyncio.CancelledError:
                if pending.failure is None:
                    with suppress(TimeoutError, CodexError):
                        async with asyncio.timeout(self.INTERRUPT_TIMEOUT):
                            await turn.interrupt()  # a job timeout stops the agent too
                raise
        except CodexError as error:
            raise AgentError(f"the {self._job.name} agent failed: {error}") from error

    async def _close(self) -> None:
        await self._codex.close()

    async def _answer(self, turn: AsyncTurnHandle, pending: PendingReply) -> Reply:
        running: dict[str, Any] = {}
        try:
            return await self._read_answer(turn, pending, running)
        finally:
            # The AI page lists only the tools that completed.
            for item in list(running.values()):
                await self._output(
                    self._line(item), self._action(item, completed=False), on_page=False
                )

    @staticmethod
    def _line(item: Any) -> str:
        """A tool item in one line."""
        match item.type:
            case "commandExecution":
                return f"▸ {item.command}"
            case "fileChange":
                return f"▸ changed {len(item.changes)} files"
            case _:
                return f"▸ {item.server}.{item.tool}"

    @staticmethod
    def _action(item: Any, *, completed: bool = True) -> ToolAction:
        """A tool item with what it was asked and, once completed, what it returned."""
        result: str | None = None
        match item.type:
            case "commandExecution":
                title, asked = f"Command {item.command}", item.command
                if completed and (item.aggregated_output is not None or item.exit_code is not None):
                    result = item.aggregated_output or ""
                    if item.exit_code:
                        result = f"{result.rstrip()}\n[Exit code {item.exit_code}]".lstrip()
                elif completed and item.status.value == "declined":
                    result = "Declined."
            case "fileChange":
                title = f"Changed {len(item.changes)} files"
                asked = "\n\n".join(
                    f"{change.kind.root.type} {change.path}\n{change.diff}".rstrip()
                    for change in item.changes
                )
                if completed:
                    result = item.status.value.capitalize() + "."
            case _:
                title = f"{item.server}.{item.tool}"
                asked = json.dumps(item.arguments, ensure_ascii=False, indent=2)
                if completed and item.error is not None:
                    result = item.error.message
                elif completed and item.result is not None:
                    result = "\n".join(
                        str(part["text"])
                        if isinstance(part, dict) and "text" in part
                        else json.dumps(part, ensure_ascii=False)
                        for part in item.result.content
                    )
                    if not result and item.result.structured_content is not None:
                        result = json.dumps(item.result.structured_content, ensure_ascii=False)
        return ToolAction.of(title, asked, result)

    async def _read_answer(
        self, turn: AsyncTurnHandle, pending: PendingReply, running: dict[str, Any]
    ) -> Reply:
        final: str | None = None
        fallback: str | None = None
        interrupted = False
        tokens_in = 0
        tokens_out = 0
        spoken: dict[str, list[str]] = {}
        pending.partial = lambda: "\n\n".join(map("".join, spoken.values()))
        async for event in turn.stream():
            payload = event.payload
            if isinstance(payload, AgentMessageDeltaNotification) and payload.turn_id == turn.id:
                spoken.setdefault(payload.item_id, []).append(payload.delta)
            elif isinstance(payload, ItemStartedNotification) and payload.turn_id == turn.id:
                item = cast(Any, getattr(payload.item, "root", payload.item))
                if item.type in _TOOL_ITEMS:
                    running[item.id] = item
            elif isinstance(payload, ItemCompletedNotification) and payload.turn_id == turn.id:
                item = cast(Any, getattr(payload.item, "root", payload.item))
                match item.type:
                    case "agentMessage":
                        if item.text.strip():
                            spoken[item.id] = [item.text]
                            await self._output(item.text)
                            fallback = item.text
                            if getattr(item.phase, "value", None) == "final_answer":
                                final = item.text
                    case kind if kind in _TOOL_ITEMS:
                        running.pop(item.id, None)
                        cut_off = (
                            self._interruption is not None and item.status.value != "completed"
                        )
                        await self._output(
                            self._line(item), self._action(item, completed=not cut_off)
                        )
            elif isinstance(payload, TurnCompletedNotification) and payload.turn.id == turn.id:
                done = payload.turn
                usage = getattr(done, "usage", None)
                if usage is not None:
                    tokens_in = max(0, int(getattr(usage, "input_tokens", 0) or 0))
                    tokens_out = max(0, int(getattr(usage, "output_tokens", 0) or 0))
                interrupted = done.status.value == "interrupted"
                if done.status.value == "failed":
                    reason = done.error.message if done.error else "the turn failed"
                    raise AgentError(f"the {self._job.name} agent failed: {reason}")
        if interrupted:
            return Reply(
                text=pending.partial(),
                interrupted=True,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
            )
        answer = final or fallback
        if answer is None:
            raise AgentError(f"the {self._job.name} agent ended without an answer")
        return Reply(text=answer.strip(), tokens_in=tokens_in, tokens_out=tokens_out)


class CodexAdapter(AgentAdapter):
    name = "codex"

    @staticmethod
    def _config(job: Job, configured_servers: tuple[str, ...] = ()) -> dict[str, Any] | None:
        """The sandbox's extra writable folders and the tool servers, when the job has some."""
        config: dict[str, Any] = {}
        if job.writable:
            config["sandbox_workspace_write"] = {"writable_roots": [str(p) for p in job.writable]}
        if job.servers:
            config["mcp_servers"] = {
                server.name: {
                    "command": server.command,
                    "args": list(server.args),
                    "env_vars": list(server.env_vars),
                    "default_tools_approval_mode": "approve",  # approvals are denied otherwise
                }
                for server in job.servers
            }
        if job.role in (Role.IMPLEMENTATION, Role.RESOLVER):
            config["shell_environment_policy"] = {"set": {"GITHUB_TOKEN": "", "GH_TOKEN": ""}}
        if job.role is Role.RESOLVER:
            config["shell_environment_policy"]["set"]["GIT_ALLOW_PROTOCOL"] = ""
        if job.role in (Role.CUSTOM, Role.RESOLVER):
            config.setdefault("sandbox_workspace_write", {})["network_access"] = False
            config["features"] = dict.fromkeys(_EXTERNAL_FEATURES, False)
            config["web_search"] = "disabled"
            config["mcp_servers"] = {name: {"enabled": False} for name in configured_servers}
        return config or None

    async def open(self, job: Job, output: Output) -> AgentSession:
        if job.access is Access.READ_TOOLS:
            raise AgentError(f"the {job.name} agent requires tools without command access")
        sandbox = Sandbox.read_only
        if job.access is Access.WORKTREE:
            full = job.role is Role.IMPLEMENTATION
            sandbox = Sandbox.full_access if full else Sandbox.workspace_write
        codex = AsyncCodex(CodexConfig(cwd=str(job.cwd)))
        try:
            await _start(codex)
            account = await codex.account()
            if getattr(account, "account", None) is None and getattr(
                account, "requires_openai_auth", False
            ):
                raise AgentError("Codex is not signed in: run `codex login` and try again")
            servers: tuple[str, ...] = ()
            if job.role in (Role.CUSTOM, Role.RESOLVER):
                config = await codex._client.request(
                    "config/read", {"cwd": str(job.cwd)}, response_model=ConfigReadResponse
                )
                servers = tuple((config.config.model_extra or {}).get("mcp_servers", {}))
            thread = await codex.thread_start(
                approval_mode=ApprovalMode.deny_all,
                cwd=str(job.cwd),
                config=self._config(job, servers),
                developer_instructions=job.instructions,
                model=job.model,
                sandbox=sandbox,
            )
        except (asyncio.CancelledError, AgentError):
            await codex.close()
            raise
        except (CodexError, OSError, RuntimeError) as error:
            await codex.close()
            raise AgentError(f"the {job.name} agent could not start: {error}") from error
        return CodexSession(codex, thread, job, output, sandbox)
