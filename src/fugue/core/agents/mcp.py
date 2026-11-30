"""A tool server an agent runs next to itself: Fugue's own tools, reached over MCP."""

from dataclasses import dataclass


@dataclass(frozen=True)
class McpServer:
    """A server the agent's SDK starts as a process and talks to over stdin and stdout.

    Not every SDK can take a tool defined in this process (Codex cannot), but all can start a
    server, so this is how Fugue gives an agent its own tools. `env_vars` names the variables of
    this process that the server inherits, so a token reaches it without being written into the
    agent's configuration."""

    name: str
    command: str
    args: tuple[str, ...] = ()
    env_vars: tuple[str, ...] = ("GITHUB_TOKEN",)
