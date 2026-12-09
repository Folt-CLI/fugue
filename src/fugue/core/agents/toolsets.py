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
import asyncio
import re
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, ConfigDict

from fugue.core.agents.mcp import McpServer
from fugue.core.agents.tools import Tool
from fugue.core.github import Github
from fugue.core.gitops import Commits, Repository
from fugue.core.reporting import Answer, Ask, ConversationOutput, ConversationReporter, Question
from fugue.errors import FlowError
from fugue.models import PullRequest, ReviewComment, ReviewThread

PROVIDERS = re.compile(
    r"\b(claude|codex|anthropic|openai|chatgpt|gpt-?\d*|gemini|copilot|llm)\b", re.IGNORECASE
)
BLOCKING = "**Blocking**"
"""What a review comment starts with when it is a blocking finding. Fugue adds it."""
UNIT_MARKER = r"\((?P<units>#[0-9]+(?:,\s*#[0-9]+)*)\)"
BLOCKING_MARKER = re.compile(
    rf"^\s*(?:\*\*Blocking(?:\*\*(?:\s+{UNIT_MARKER})?:?|[.:]\*\*)|Blocking[.:])\s*",
    re.I,
)


def latest_named_unit(marker: str, units: tuple[int, ...]) -> int | None:
    named = [int(number.strip().removeprefix("#")) for number in marker.split(",")]
    if not units:
        return named[-1]
    return next((unit for unit in reversed(units) if unit in named), None)


def finding_unit(body: str) -> int | None:
    """Read the unit from a posted blocking finding."""
    match = re.match(r"^\*\*Blocking\*\* \(#([0-9]+)\):", body)
    return int(match[1]) if match else None


class InlineComment(BaseModel):
    path: str
    line: int
    body: str
    unit: int | None = None


type Verdict = Literal["request_changes", "approve"]


class PullTools:
    """The tools on one pull request. `reviewer` chooses the identity replies are posted with and
    whether the tools that only a reviewer has are offered."""

    def __init__(
        self, github: Github, number: int, *, reviewer: bool, units: tuple[int, ...] = ()
    ) -> None:
        self._github = github
        self._number = number
        self._reviewer = reviewer
        self._units = units

    @staticmethod
    def server(
        root: Path, number: int, *, reviewer: bool, units: tuple[int, ...] = ()
    ) -> McpServer:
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
                *(arg for unit in units for arg in ("--unit", str(unit))),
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
        found = self._review_comments(verdict, summary, comments, units=self._units)
        if len(self._units) > 1 and comments:
            pull = await self._github.pr.get(self._number)
            commits = Commits(self._github.repository.root)
            removed = await commits.removed_review_lines(
                pull.head, pull.base, {(c.path, c.line) for c in comments}
            )
            for index, comment in enumerate(comments):
                posted = found[index]
                if self._named_unit(comment, self._units) is None:
                    line = None if (comment.path, comment.line) in removed else comment.line
                    unit = await commits.last_unit(
                        pull.head, pull.base, comment.path, line, self._units
                    )
                    if unit is None:
                        raise ValueError(
                            f"{comment.path}:{comment.line} is outside the change. "
                            'Report this finding under "Outside the change" in your final message.'
                        )
                    body = posted.body.removeprefix(BLOCKING)
                    posted = posted.model_copy(update={"body": f"{BLOCKING} (#{unit}){body}"})
                if (comment.path, comment.line) in removed:
                    posted = posted.model_copy(update={"side": "LEFT"})
                found[index] = posted
        return await self._post_review(verdict, summary, found)

    # ----- inside -----

    async def _post_review(
        self,
        verdict: Verdict,
        summary: str,
        comments: list[ReviewComment],
        *,
        commit: str | None = None,
    ) -> str:
        review = await self._github.review.submit(
            self._number,
            summary,
            event="APPROVE" if verdict == "approve" else "REQUEST_CHANGES",
            comments=comments,
            commit=commit,
        )
        return f"Submitted: {review.state}."

    @classmethod
    def _review_comments(
        cls,
        verdict: Verdict,
        summary: str,
        comments: list[InlineComment] | None,
        *,
        units: tuple[int, ...] = (),
    ) -> list[ReviewComment]:
        found = comments or []
        cls._clean(summary, *(c.body for c in found))
        if verdict == "approve" and found:
            raise ValueError("an approval has no comments: use request_changes for findings")
        if verdict == "request_changes" and not found:
            raise ValueError("request_changes needs a comment for each blocking finding")
        posted = []
        for comment in found:
            marker = BLOCKING_MARKER.match(comment.body)
            unit = cls._named_unit(comment, units)
            if unit is None and len(units) == 1:
                unit = units[0]
            prefix = f"{BLOCKING} (#{unit})" if unit is not None else BLOCKING
            body = comment.body[marker.end() :] if marker else comment.body
            posted.append(
                ReviewComment(path=comment.path, line=comment.line, body=f"{prefix}: {body}")
            )
        return posted

    @staticmethod
    def _named_unit(comment: InlineComment, units: tuple[int, ...]) -> int | None:
        marker = BLOCKING_MARKER.match(comment.body)
        named = latest_named_unit(marker["units"], units) if marker and marker["units"] else None
        if not units:
            return comment.unit if comment.unit is not None else named
        return next((unit for unit in reversed(units) if unit in (comment.unit, named)), None)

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


class PullInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ThreadInput(PullInput):
    thread_id: str


class ReplyInput(ThreadInput):
    body: str


class ReviewInput(PullInput):
    verdict: Verdict
    summary: str
    comments: list[InlineComment] | None = None


class ConversationPullTools:
    """The run's pull request tools, with confirmation inside the conversation thread."""

    def __init__(
        self,
        github: Github,
        current_pull: Callable[[], PullRequest | None],
        ask: Callable[[Question], Awaitable[Answer]],
        reporter: ConversationReporter,
        thread: str,
        run_is_read_only: Callable[[], bool],
    ) -> None:
        self._github = github
        self._current_pull = current_pull
        self._ask = ask
        self._reporter = reporter
        self._thread = thread
        self._run_is_read_only = run_is_read_only

    def tools(self) -> tuple[Tool, ...]:
        return (
            Tool(
                "list_threads",
                "List review conversations on the run's pull request, including resolved ones.",
                PullInput.model_json_schema(),
                self._list_threads,
                read_only=True,
                available=self._available,
            ),
            Tool(
                "reply_as_author",
                "Propose a reply as the author to a review conversation from list_threads.",
                ReplyInput.model_json_schema(),
                self._author_reply,
                available=self._available,
            ),
            Tool(
                "reply_as_reviewer",
                "Propose a reply as the reviewer to a review conversation from list_threads.",
                ReplyInput.model_json_schema(),
                self._reviewer_reply,
                available=self._available,
            ),
            Tool(
                "resolve_thread",
                "Propose resolving a review conversation from list_threads as the author.",
                ThreadInput.model_json_schema(),
                self._resolve,
                available=self._available,
            ),
            Tool(
                "submit_review",
                "Propose a review as the reviewer. Approve without comments or request changes "
                "with one inline comment per blocking finding.",
                ReviewInput.model_json_schema(),
                self._submit,
                available=self._available,
            ),
        )

    def _available(self) -> bool:
        return self._current_pull() is not None

    def _pull(self) -> PullRequest:
        pull = self._current_pull()
        if pull is None:
            raise FlowError("The run has no pull request yet, so its review tools are unavailable.")
        return pull

    async def _list_threads(self, _: dict[str, Any]) -> str:
        return await PullTools(self._github, self._pull().number, reviewer=True).list_threads()

    async def _review_thread(self, pull: PullRequest, thread_id: str) -> ReviewThread:
        for thread in await self._github.review.threads(pull.number):
            if thread.id == thread_id:
                return thread
        raise FlowError(f"Review conversation {thread_id!r} is not on pull request #{pull.number}.")

    async def _author_reply(self, args: dict[str, Any]) -> str:
        return await self._reply(ReplyInput.model_validate(args), reviewer=False)

    async def _reviewer_reply(self, args: dict[str, Any]) -> str:
        return await self._reply(ReplyInput.model_validate(args), reviewer=True)

    async def _reply(self, args: ReplyInput, *, reviewer: bool) -> str:
        PullTools._clean(args.body)
        pull = self._pull()
        thread = await self._review_thread(pull, args.thread_id)
        role = "reviewer" if reviewer else "author"
        action = (
            f"Reply as {role} to review conversation {thread.id} on pull request #{pull.number}"
        )
        preview = self._preview(f"{PullTools._show(thread)}\n\nReply:\n{args.body}")
        tools = PullTools(self._github, pull.number, reviewer=reviewer)
        return await self._confirm(pull, action, preview, lambda: tools.reply(thread.id, args.body))

    async def _resolve(self, args: dict[str, Any]) -> str:
        pull = self._pull()
        thread = await self._review_thread(pull, ThreadInput.model_validate(args).thread_id)
        if thread.resolved:
            return "This review conversation is already resolved."
        action = f"Resolve review conversation {thread.id} on pull request #{pull.number}"
        tools = PullTools(self._github, pull.number, reviewer=True)
        return await self._confirm(
            pull,
            action,
            self._preview(PullTools._show(thread)),
            lambda: tools.resolve_thread(thread.id),
        )

    async def _submit(self, args: dict[str, Any]) -> str:
        request = ReviewInput.model_validate(args)
        comments = PullTools._review_comments(request.verdict, request.summary, request.comments)
        pull = self._pull()
        action = f"Submit a review as reviewer on pull request #{pull.number}"
        verdict = request.verdict.replace("_", " ").capitalize()
        details = [
            f"{verdict} on commit {pull.sha}",
            request.summary,
            *(f"{comment.path}:{comment.line}\n{comment.body}" for comment in comments),
        ]
        tools = PullTools(self._github, pull.number, reviewer=True)
        return await self._confirm(
            pull,
            action,
            self._preview("\n\n".join(details)),
            lambda: tools._post_review(request.verdict, request.summary, comments, commit=pull.sha),
            head=pull.sha,
        )

    async def _confirm(
        self,
        pull: PullRequest,
        action: str,
        preview: str,
        perform: Callable[[], Awaitable[str]],
        *,
        head: str | None = None,
    ) -> str:
        if self._run_is_read_only():
            raise FlowError("The run has ended and is read-only.")
        answer = await self._ask(Ask(text=f"{action}?", body=preview, asked_by=self._thread))
        if answer.other or answer.values != ("yes",):
            return "The developer declined. Nothing was sent."
        # Keep the result of an already confirmed request even if the agent's reply is stopped.
        task = asyncio.create_task(self._perform(pull, action, perform, head=head))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            with suppress(Exception):
                await asyncio.shield(task)
            raise

    async def _perform(
        self,
        pull: PullRequest,
        action: str,
        perform: Callable[[], Awaitable[str]],
        *,
        head: str | None,
    ) -> str:
        if self._run_is_read_only():
            raise FlowError("The run has ended and is read-only.")
        current = self._pull()
        if current.number != pull.number or (head is not None and current.sha != head):
            raise FlowError(
                "The pull request changed while awaiting confirmation. Propose it again."
            )
        result = await perform()
        await self._reporter.report(
            ConversationOutput(
                thread=self._thread,
                text=f"{action}. Confirmed by the developer. {result}",
                notice=True,
            )
        )
        return result

    @staticmethod
    def _preview(text: str) -> str:
        fence = "`" * max(3, 1 + max(map(len, re.findall(r"`+", text)), default=0))
        return f"{fence}\n{text}\n{fence}"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="fugue.core.agents.toolsets")
    parser.add_argument("role", choices=["review", "author"])
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--unit", type=int, action="append", default=[])
    options = parser.parse_args(argv)
    github = Github(repository=Repository.discover(options.repo_root))
    server = MCPServer("fugue")
    PullTools(
        github, options.pr, reviewer=options.role == "review", units=tuple(options.unit)
    ).register(server)
    server.run()


if __name__ == "__main__":
    main()
