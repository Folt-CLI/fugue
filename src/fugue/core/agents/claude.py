"""The Claude adapter: runs a job on the Claude Agent SDK, which drives the local Claude Code.

It uses the login Claude Code already has; Fugue never handles credentials. Claude Code's own
settings of the user are not loaded (`setting_sources=["project"]` loads only the repository's own
CLAUDE.md and project settings), and the session is told not to add a co-author line.
"""

import json
import os
import re
from collections.abc import Sequence
from functools import partial
from typing import Any, ClassVar, cast

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ClaudeSDKError,
    CLINotFoundError,
    HookContext,
    HookInput,
    HookJSONOutput,
    HookMatcher,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    create_sdk_mcp_server,
    tool,
)

from fugue.core.agents.adapter import AgentAdapter, AgentSession, Output, PendingReply, Reply
from fugue.core.agents.job import Access, Job
from fugue.core.agents.prompts import Role
from fugue.core.agents.tools import Tool
from fugue.core.agents.web_research import WebResearch
from fugue.core.gitops import Commits
from fugue.core.reporting import ToolAction
from fugue.errors import AgentError

SERVER = "fugue"
"""The name of the server that carries Fugue's own tools; a tool is `mcp__fugue__<name>`."""


class ClaudeSession(AgentSession):
    def __init__(
        self,
        client: ClaudeSDKClient,
        job: Job,
        output: Output,
        adapter: "ClaudeAdapter",
        connected_tools: tuple[Tool, ...],
    ) -> None:
        super().__init__()
        self._client = client
        self._job = job
        self._output = output
        self._adapter = adapter
        self._session_id: str | None = None
        self._read_only_connected = False
        self._connected_tools = connected_tools

    async def _send_read_only(self, message: str, pending: PendingReply) -> Reply:
        if not self._read_only_connected:
            if not self._session_id:
                raise AgentError(f"the {self._job.name} agent has no session to resume")
            await self._client.disconnect()
            job = self._job.for_read_only_talk(Access.READ_TOOLS)
            self._client = await self._adapter._connect(job, resume=self._session_id)
            self._read_only_connected = True
        return await self._send(message, pending)

    async def _send(self, message: str, pending: PendingReply) -> Reply:
        try:
            if not self._read_only_connected:
                await self._refresh_tools()
            await self._client.query(message)
            pending.started(self._client.interrupt)
            return await self._answer(pending)
        except CLINotFoundError as error:
            raise AgentError(
                "Claude Code was not found: install it and sign in with `claude`"
            ) from error
        except ClaudeSDKError as error:
            raise AgentError(f"the {self._job.name} agent failed: {error}") from error

    async def _refresh_tools(self) -> None:
        tools = self._job.available_tools()
        if tools == self._connected_tools:
            return
        # The SDK fixes the in-process MCP tool list at connection time.
        await self._client.disconnect()
        job = self._job.model_copy(update={"tools": tools})
        self._client = await self._adapter._connect(job, resume=self._session_id)
        self._connected_tools = tools

    async def _close(self) -> None:
        await self._client.disconnect()

    async def _answer(self, pending: PendingReply) -> Reply:
        running: dict[str, ToolUseBlock] = {}
        try:
            return await self._read_answer(pending, running)
        finally:
            for use in list(running.values()):
                await self._show_tool(use, None)

    async def _show_tool(self, use: ToolUseBlock, result: str | None) -> None:
        """Report a tool to the thread; the AI page had its line when it started."""
        action = ToolAction.of(
            f"{use.name} {self._brief(use.input)}",
            "\n".join(f"{name}: {self._plain(value)}" for name, value in use.input.items()),
            result,
        )
        await self._output(self._line(use), action, on_page=False)

    async def _read_answer(self, pending: PendingReply, running: dict[str, ToolUseBlock]) -> Reply:
        spoken: list[str] = []
        partial: dict[tuple[str | None, int], list[str]] = {}
        pending.partial = lambda: "\n\n".join([*spoken, *map("".join, partial.values())])
        message_id: str | None = None
        async for message in self._client.receive_response():
            if isinstance(message, StreamEvent) and message.parent_tool_use_id is None:
                event = message.event
                if event["type"] == "message_start":
                    message_id = event["message"]["id"]
                elif (
                    event["type"] == "content_block_start"
                    and event["content_block"]["type"] == "text"
                    and event["content_block"]["text"]
                ):
                    partial[message_id, event["index"]] = [event["content_block"]["text"]]
                elif (
                    event["type"] == "content_block_delta"
                    and event["delta"]["type"] == "text_delta"
                ):
                    partial.setdefault((message_id, event["index"]), []).append(
                        event["delta"]["text"]
                    )
            elif isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock) and block.text.strip():
                        # A complete block supersedes the deltas already received for it.
                        if message.parent_tool_use_id is None:
                            for key, parts in partial.items():
                                if key[0] in (None, message.message_id) and block.text.startswith(
                                    "".join(parts)
                                ):
                                    del partial[key]
                                    break
                        spoken.append(block.text)
                        await self._output(block.text)
                    elif isinstance(block, ToolUseBlock):
                        running[block.id] = block
                        await self._output(self._line(block), in_thread=False)
            elif isinstance(message, UserMessage) and isinstance(message.content, list):
                for block in message.content:
                    if isinstance(block, ToolResultBlock) and block.tool_use_id in running:
                        # A tool cut off by an interrupt is answered with a stand-in error.
                        cut_off = block.is_error and self._interruption is not None
                        await self._show_tool(
                            running.pop(block.tool_use_id),
                            None if cut_off else self._returned(block.content),
                        )
            elif isinstance(message, ResultMessage):
                self._session_id = message.session_id
                tokens_in, tokens_out = _extract_usage(getattr(message, "usage", None))
                if message.terminal_reason in ("aborted_streaming", "aborted_tools"):
                    return Reply(
                        text=pending.partial(),
                        interrupted=True,
                        tokens_in=tokens_in,
                        tokens_out=tokens_out,
                    )
                if message.is_error:
                    raise AgentError(self._failure(message))
                combined = "\n\n".join(spoken).strip()
                answer = (message.result or combined).strip()
                if answer and answer != combined and all(answer != text.strip() for text in spoken):
                    await self._output(answer)
                return Reply(text=answer, tokens_in=tokens_in, tokens_out=tokens_out)
        raise AgentError(f"the {self._job.name} agent ended without an answer")

    def _failure(self, result: ResultMessage) -> str:
        reason = result.result or "; ".join(result.errors or []) or result.subtype
        hint = ""
        if result.api_error_status in (401, 403) or "login" in reason.casefold():
            hint = ". Sign in with `claude` and try again"
        return f"the {self._job.name} agent failed: {reason}{hint}"

    def _line(self, use: ToolUseBlock) -> str:
        return f"▸ {use.name} {self._brief(use.input)}"

    @staticmethod
    def _plain(value: Any) -> str:
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    @staticmethod
    def _returned(content: str | list[dict[str, Any]] | None) -> str:
        """A tool's result as text. A part that is not text is named by its type."""
        if isinstance(content, str):
            return content
        return "\n".join(
            str(part.get("text", "")) if part.get("type") == "text" else f"[{part.get('type')}]"
            for part in content or []
        )

    @staticmethod
    def _brief(arguments: dict[str, Any]) -> str:
        """What a tool was asked, in one short line."""
        text = " ".join(str(value) for value in arguments.values())
        return text if len(text) <= 100 else text[:97] + "..."


def _extract_usage(usage: Any) -> tuple[int, int]:
    """Read real input/output token counts from a ResultMessage usage mapping or object."""
    if usage is None:
        return 0, 0
    if isinstance(usage, dict):
        inp = int(usage.get("input_tokens") or 0) + int(usage.get("cache_read_input_tokens") or 0)
        out = int(usage.get("output_tokens") or 0)
        return max(0, inp), max(0, out)
    inp = int(getattr(usage, "input_tokens", 0) or 0) + int(
        getattr(usage, "cache_read_input_tokens", 0) or 0
    )
    out = int(getattr(usage, "output_tokens", 0) or 0)
    return max(0, inp), max(0, out)


class ClaudeAdapter(AgentAdapter):
    name = "claude"

    READ_TOOLS: ClassVar[tuple[str, ...]] = ("Read", "Glob", "Grep")
    WRITE_TOOLS: ClassVar[tuple[str, ...]] = ("Read", "Edit", "Write", "Glob", "Grep", "Bash")
    READ_COMMANDS: ClassVar[tuple[str, ...]] = (
        "git log",
        "git diff",
        "git show",
        "git status",
        "git blame",
        "git ls-files",
        "git rev-parse",
        "ls",
    )
    """The only commands a read-only agent may run."""
    FORBIDDEN: ClassVar[re.Pattern[str]] = re.compile(r"\bgit\b[^;&|]*\bpush\b|(^|[;&|\s])gh\b")
    """What an agent that may write must never run: pushing is Fugue's job, and `gh` reaches
    GitHub with the person's own login."""
    FORBIDDEN_RESOLVER: ClassVar[re.Pattern[str]] = re.compile(
        r"\bgit\b[^;&|\n]*\b(?:commit|merge\b[^;&|\n]*--continue)\b"
    )
    SETTINGS: ClassVar[str] = json.dumps({"attribution": {"commit": "", "pr": ""}})
    """No `Co-Authored-By` line on commits, and no footer on pull requests."""

    async def open(self, job: Job, output: Output) -> AgentSession:
        tools = job.available_tools()
        initial = job.model_copy(update={"tools": tools})
        return ClaudeSession(await self._connect(initial), job, output, self, tools)

    async def _connect(self, job: Job, *, resume: str | None = None) -> ClaudeSDKClient:
        options = self._options(job)
        if resume is not None:
            options.resume = resume
            if job.role is not Role.QUESTION:
                options.settings = json.dumps({"disableAllHooks": True})
        client = ClaudeSDKClient(options)
        try:
            await client.connect()
        except CLINotFoundError as error:
            raise AgentError(
                "Claude Code was not found: install it and sign in with `claude`"
            ) from error
        except ClaudeSDKError as error:
            raise AgentError(f"the {job.name} agent could not start: {error}") from error
        return client

    # ----- inside -----

    def _options(self, job: Job) -> ClaudeAgentOptions:
        writes = job.access is Access.WORKTREE
        custom = job.role is Role.CUSTOM
        resolver = job.role is Role.RESOLVER
        read_tools_only = job.access is Access.READ_TOOLS or (custom and not writes)
        if writes:
            built_in = self.WRITE_TOOLS
            allowed = list(built_in)
        elif job.role is Role.LOOKUP:
            built_in = ()
            allowed = []
        elif read_tools_only:
            built_in = self.READ_TOOLS
            allowed = list(built_in)
        else:
            built_in = (*self.READ_TOOLS, "Bash")
            allowed = [
                *self.READ_TOOLS,
                *(f"Bash({command}:*)" for command in self.READ_COMMANDS),
            ]
        hook = None
        if job.role is Role.QUESTION:
            built_in = (*built_in, "WebSearch")
            allowed.append("WebSearch")
            hook = self._public_web_search(job)
        elif writes and resolver:
            hook = HookMatcher(
                matcher="Bash", hooks=[partial(self._guard, resolver=True)], on_failure="block"
            )
        elif writes:
            hook = HookMatcher(matcher="Bash", hooks=[self._guard])
        servers: dict[str, Any] = {}
        if job.tools:
            servers[SERVER] = self.tool_server(job.tools)
            allowed += [f"mcp__{SERVER}__{item.name}" for item in job.tools]
        for server in job.servers:
            servers[server.name] = {
                "type": "stdio",
                "command": server.command,
                "args": list(server.args),
                "env": {name: os.environ[name] for name in server.env_vars if name in os.environ},
            }
            allowed.append(f"mcp__{server.name}")
        settings = self.SETTINGS
        env = {"GITHUB_TOKEN": "", "GH_TOKEN": ""} if writes else {}
        if writes and (custom or resolver):
            sandbox: dict[str, Any] = {
                "enabled": True,
                "failIfUnavailable": True,
                "autoAllowBashIfSandboxed": False,
                "allowUnsandboxedCommands": False,
                "network": {"allowedDomains": []},
            }
            settings_data = {**json.loads(settings), "sandbox": sandbox}
            if resolver:
                git_dirs = Commits(job.cwd).git_dirs()
                git_paths = list(
                    dict.fromkeys(str(path) for path in (job.cwd.resolve() / ".git", *git_dirs))
                )
                sandbox["excludedCommands"] = []
                sandbox["filesystem"] = {"denyWrite": git_paths}
                sandbox["network"].update(allowAllUnixSockets=False, allowUnixSockets=[])
                settings_data["permissions"] = {
                    "deny": [
                        f"Edit(/{path}{suffix})" for path in git_paths for suffix in ("", "/**")
                    ]
                }
                env["GIT_ALLOW_PROTOCOL"] = ""
            settings = json.dumps(settings_data)
        return ClaudeAgentOptions(
            system_prompt={"type": "preset", "preset": "claude_code", "append": job.instructions},
            cwd=job.cwd,
            tools=list(built_in),
            allowed_tools=allowed,
            permission_mode="dontAsk",
            mcp_servers=servers,
            strict_mcp_config=True,
            # Project hooks run outside the sandbox.
            setting_sources=[]
            if read_tools_only or custom or resolver or job.role is Role.REVIEWER
            else ["project"],
            # The SDK passes on Fugue's environment, so the tokens are blanked for a writer.
            env=env,
            settings=settings,
            model=job.model,
            max_turns=job.max_turns,
            include_partial_messages=True,
            hooks={"PreToolUse": [hook]} if hook is not None else None,
        )

    @staticmethod
    def _public_web_search(job: Job) -> HookMatcher:
        research = WebResearch(job.cwd)

        async def guard(
            data: HookInput, tool_use_id: str | None, context: HookContext
        ) -> HookJSONOutput:
            if data["hook_event_name"] == "PreToolUse" and research.permits(data["tool_input"]):
                return {}
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": (
                        "Use only general public technical terms, product names and versions. "
                        "Leave out private values, URLs, identifying details and domain filters."
                    ),
                }
            }

        return HookMatcher(matcher="WebSearch", hooks=[guard], on_failure="block")

    async def _guard(
        self,
        data: HookInput,
        tool_use_id: str | None,
        context: HookContext,
        *,
        resolver: bool = False,
    ) -> HookJSONOutput:
        """Guard shell commands that write to Git or reach GitHub."""
        command = str((cast(dict[str, Any], data).get("tool_input") or {}).get("command", ""))
        if resolver and self.FORBIDDEN_RESOLVER.search(command):
            reason = "Fugue commits the merge."
        elif self.FORBIDDEN.search(command):
            reason = "Pushing and GitHub are done by Fugue, not by you."
        else:
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }

    @staticmethod
    def tool_server(tools: Sequence[Tool]) -> Any:
        wrapped = []
        for item in tools:

            @tool(item.name, item.description, item.schema)
            async def call(arguments: dict[str, Any], _item: Tool = item) -> dict[str, Any]:
                return {"content": [{"type": "text", "text": await _item.run(arguments)}]}

            wrapped.append(call)
        return create_sdk_mcp_server(SERVER, tools=wrapped)
