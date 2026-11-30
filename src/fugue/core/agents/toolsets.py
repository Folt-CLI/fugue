"""The tools an agent has on one pull request, served over MCP.

    python -m fugue.core.agents.toolsets review --repo-root <path> --pr <number>
    python -m fugue.core.agents.toolsets author --repo-root <path> --pr <number>

A server is bound to one repository and one pull request when it starts, so the agent cannot
reach another. The reviewer can read the conversations, submit a review, reply as the reviewer app
and resolve a conversation. The author (the implementation) can read the conversations and reply
as the author's account, to say a finding is not valid and why. Neither can merge, close or push.
What they write must not name an AI tool, model or provider.
"""

import argparse
import re
import sys
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel

from fugue.core.agents.mcp import McpServer
from fugue.core.github import Github
from fugue.core.gitops import Repository
from fugue.models import ReviewComment, ReviewThread

PROVIDERS = re.compile(
    r"\b(claude|codex|anthropic|openai|chatgpt|gpt-?\d*|gemini|copilot|llm)\b", re.IGNORECASE
)
BLOCKING = "**Blocking**"
"""What a review comment starts with when it is a blocking finding. Fugue adds it."""


class InlineComment(BaseModel):
    path: str
    line: int
    body: str


class PullTools:
    """The tools on one pull request. `reviewer` chooses the identity replies are posted with and
    whether the tools that only a reviewer has are offered."""

    def __init__(self, github: Github, number: int, *, reviewer: bool) -> None:
        self._github = github
        self._number = number
        self._reviewer = reviewer

    @staticmethod
    def server(root: Path, number: int, *, reviewer: bool) -> McpServer:
        """The server to start for a pull request, as an agent's SDK needs it described."""
        role = "review" if reviewer else "author"
        return McpServer(
            name="fugue",
            command=sys.executable,
            args=(
                "-m",
                "fugue.core.agents.toolsets",
                role,
                "--repo-root",
                str(root),
                "--pr",
                str(number),
            ),
        )

    def register(self, server: MCPServer) -> None:
        server.add_tool(self.list_threads)
        server.add_tool(self.reply)
        if self._reviewer:
            server.add_tool(self.resolve_thread)
            server.add_tool(self.submit_review)

    async def list_threads(self) -> str:
        """The conversations on the lines of this pull request, with their ids, where they are,
        whether they are resolved, and every comment in them in order."""
        threads = await self._github.review.threads(self._number)
        if not threads:
            return "There are no conversations on this pull request."
        return "\n\n".join(self._show(thread) for thread in threads)

    async def reply(self, thread_id: str, body: str) -> str:
        """Answer in a conversation, by its id from `list_threads`."""
        self._clean(body)
        await self._github.review.reply(thread_id, body, reviewer=self._reviewer)
        return "Posted."

    async def resolve_thread(self, thread_id: str) -> str:
        """Mark a conversation resolved, because the code now answers what it raised."""
        await self._github.review.resolve(thread_id)
        return "Resolved."

    async def submit_review(
        self,
        verdict: Literal["request_changes", "approve"],
        summary: str,
        comments: list[InlineComment] | None = None,
    ) -> str:
        """Submit your review of the pull request. Use `request_changes` with one comment for
        each blocking finding, on the line of the changed code it is about, or `approve` with no
        comments when nothing blocks. Do not put non-blocking findings in a review."""
        found = comments or []
        self._clean(summary, *(c.body for c in found))
        if verdict == "approve" and found:
            raise ValueError("an approval has no comments: use request_changes for findings")
        if verdict == "request_changes" and not found:
            raise ValueError("request_changes needs a comment for each blocking finding")
        review = await self._github.review.submit(
            self._number,
            summary,
            event="APPROVE" if verdict == "approve" else "REQUEST_CHANGES",
            comments=[
                ReviewComment(path=c.path, line=c.line, body=f"{BLOCKING}: {c.body}") for c in found
            ],
        )
        return f"Submitted: {review.state}."

    # ----- inside -----

    @staticmethod
    def _clean(*texts: str) -> None:
        for text in texts:
            if PROVIDERS.search(text):
                raise ValueError("do not name an AI tool, model or provider: use roles")

    @staticmethod
    def _show(thread: ReviewThread) -> str:
        state = "resolved" if thread.resolved else "open"
        where = f"{thread.path}:{thread.line}" if thread.line else thread.path
        lines = [f"[{thread.id}] {where} ({state})"]
        lines += [f"  {comment.author}: {comment.body}" for comment in thread.comments]
        return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="fugue.core.agents.toolsets")
    parser.add_argument("role", choices=["review", "author"])
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--pr", type=int, required=True)
    options = parser.parse_args(argv)
    github = Github(repository=Repository.discover(options.repo_root))
    server = MCPServer("fugue")
    PullTools(github, options.pr, reviewer=options.role == "review").register(server)
    server.run()


if __name__ == "__main__":
    main()
