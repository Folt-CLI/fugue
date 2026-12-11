import asyncio
from pathlib import Path

from claude_agent_sdk import PreToolUseHookInput

from fugue.core.agents import Access, AgentRunner, FakeAdapter, Job, Prompts, Role
from fugue.core.agents.claude import ClaudeAdapter
from fugue.core.agents.codex import CodexAdapter
from fugue.core.gitops import Worktree
from fugue.core.reporting import SilentReporter
from fugue.core.work.delivery.resolution import Outcome
from fugue.core.work.delivery.resolver import SdkResolver


def test_job_has_no_git_write_access(tmp_path: Path) -> None:
    adapter = FakeAdapter(["## Resolved\n\nChecks passed."])
    resolver = SdkResolver(AgentRunner({"claude": adapter}), Prompts())
    worktree = Worktree(
        path=tmp_path, branch="task/1-title", base="develop", new_branch=False, reused=True
    )

    result = asyncio.run(resolver.run(worktree, "# Conflicted files", 1, SilentReporter()))

    assert result.outcome is Outcome.RESOLVED
    job = adapter.sessions[0].job
    assert job.role is Role.RESOLVER
    assert job.name == "resolver"
    assert job.cwd == worktree.path
    assert job.input == "# Conflicted files"
    assert job.access is Access.WORKTREE
    assert job.writable == ()
    assert job.servers == ()
    assert "## Needs context" in job.instructions


def job_for(role: Role) -> Job:
    return Job(
        role=role, name=role.value, instructions="", input="", cwd=Path(), access=Access.WORKTREE
    )


async def denied(role: Role, command: str) -> bool:
    options = ClaudeAdapter()._options(job_for(role))
    assert options.hooks is not None
    hook = options.hooks["PreToolUse"][0].hooks[0]
    data: PreToolUseHookInput = {
        "hook_event_name": "PreToolUse",
        "session_id": "session",
        "transcript_path": "",
        "cwd": ".",
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "tool_use_id": "tool",
    }
    result = await hook(data, "tool", {"signal": None})
    output = result.get("hookSpecificOutput", {})
    return isinstance(output, dict) and output.get("permissionDecision") == "deny"


def test_claude_guard_denies_commit() -> None:
    async def check() -> None:
        assert await denied(Role.RESOLVER, "git commit -m x")
        assert await denied(Role.RESOLVER, "git -C . commit -m x")
        assert await denied(Role.RESOLVER, "git merge --continue")
        assert await denied(Role.RESOLVER, "git push")
        assert not await denied(Role.RESOLVER, "git status")
        assert not await denied(Role.IMPLEMENTATION, "git commit -m x")

    asyncio.run(check())


def test_codex_resolver_has_no_token() -> None:
    assert CodexAdapter._config(job_for(Role.RESOLVER)) == {
        "shell_environment_policy": {"set": {"GITHUB_TOKEN": "", "GH_TOKEN": ""}}
    }
