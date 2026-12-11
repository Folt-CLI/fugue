"""A job: one piece of work for an agent, described without saying which SDK does it."""

from collections.abc import Callable
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from fugue.core.agents.mcp import McpServer
from fugue.core.agents.prompts import Role, Template
from fugue.core.agents.tools import Tool


class Access(StrEnum):
    """What an agent may do to the repository."""

    READ_ONLY = "read_only"  # read the code and run read-only commands; change nothing
    READ_TOOLS = "read_tools"  # read through tools only, with no command access
    WORKTREE = "worktree"  # change files and run commands inside the worktree


class Job(BaseModel):
    """What an agent is asked to do.

    `instructions` are the agent's standing instructions (its role's prompt and the template its
    answer must follow); `input` is the work itself. `name` says which agent it is in the AI
    window, unique within a run (`plan`, `reviewer 2`). `template`, when there is one, is what
    the final answer is checked against. `tools` are the extra tools the agent gets, such as
    asking the person a question. `model` leaves the choice to the adapter when it is None.
    `also_accepts` is a pattern for an answer that is allowed to skip the template, such as a
    plan agent saying a unit must be promoted. `writable` are folders outside `cwd` that a job
    with write access may also write to, such as the git data a commit in a worktree needs.
    `check` finds what is wrong with an answer beyond its template: it returns the problems, or
    none. `retries` overrides the runner's limit for corrections. `servers` are tool servers
    started for the agent: Fugue's own tools, over MCP.
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    role: Role
    name: str
    instructions: str
    input: str
    cwd: Path
    access: Access = Access.READ_ONLY
    template: Template | None = None
    tools: tuple[Tool, ...] = ()
    model: str | None = None
    max_turns: int | None = None
    timeout: float | None = None
    also_accepts: str | None = None
    writable: tuple[Path, ...] = ()
    servers: tuple[McpServer, ...] = ()
    check: Callable[[str], list[str]] | None = None
    retries: int | None = None

    def available_tools(self) -> tuple[Tool, ...]:
        """The tools currently offered to the agent."""
        return tuple(tool for tool in self.tools if tool.available is None or tool.available())

    def for_read_only_talk(self, access: Access) -> "Job":
        """Keep the job's context without its write access or work tools."""
        return self.model_copy(
            update={"access": access, "tools": (), "servers": (), "writable": ()}
        )
