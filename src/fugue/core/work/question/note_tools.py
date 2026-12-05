"""Preview and add a Question's note to another ticket."""

import json
import re
from asyncio import Lock
from datetime import date
from functools import partial
from typing import Any

from githubkit.exception import RequestError
from pydantic import BaseModel, ConfigDict, Field

from fugue.core.agents.conversation_agent import QuestionConversationAgent
from fugue.core.agents.tools import QuestionReporter, Tool, WriteConfirmation
from fugue.core.flow import Sections
from fugue.core.github import Github
from fugue.core.work.question.idea import Paragraph
from fugue.errors import FlowError, GitHubError
from fugue.models import Ticket


class NoteDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    number: int = Field(gt=0, description="Number of the other ticket in this repository.")
    idea: Paragraph = Field(description="The idea that belongs with the other ticket's work.")
    judgment: Paragraph = Field(description="A brief thought on why the idea may help or hurt.")


class QuestionNoteTools:
    PREVIEW_CHANGED = json.dumps({"status": "preview_changed"})

    def __init__(self, github: Github, question: int, lock: Lock) -> None:
        self._github = github
        self._question = question
        self._lock = lock

    def tools(self, reporter: QuestionReporter) -> tuple[Tool, ...]:
        return (
            Tool(
                "add_ticket_note",
                "Preview a dated note under Notes in another open ticket's Details. Use the "
                "idea and a surface judgment from the discussion, without researching how to "
                "implement it. Only the developer's confirmation writes the note.",
                NoteDraft.model_json_schema(),
                partial(
                    self._propose,
                    confirmation=WriteConfirmation(reporter, QuestionConversationAgent.name),
                ),
            ),
        )

    async def _propose(self, args: dict[str, Any], *, confirmation: WriteConfirmation) -> str:
        try:
            draft = NoteDraft.model_validate(args)
            if draft.number == self._question:
                raise FlowError("Choose a ticket other than the current Question.")
            async with self._lock:
                return await self._preview(draft, confirmation)
        except (ValueError, FlowError, GitHubError, RequestError) as error:
            return json.dumps({"error": str(error)}, ensure_ascii=False)

    async def _read_target(self, number: int) -> Ticket:
        ticket = await self._github.issue.get(number)
        if ticket.state == "closed":
            raise FlowError(f"Cannot add a note to #{number} because it is closed.")
        if ticket.issue_type.casefold() == "epic":
            raise FlowError(f"Cannot add a note to #{number} because it is an Epic.")
        return ticket

    async def _preview(self, draft: NoteDraft, confirmation: WriteConfirmation) -> str:
        ticket = await self._read_target(draft.number)
        row = (
            f"- {date.today().isoformat()} (Question #{self._question}): "
            f"**Idea:** {draft.idea} **Judgment:** {draft.judgment}"
        )
        refreshed = False

        async def apply(title: str, details: str | None, updated: str) -> str:
            nonlocal ticket
            ticket = await self._read_target(draft.number)
            if Sections.get(ticket.body, "Details") != details or ticket.title != title:
                return self.PREVIEW_CHANGED
            await self._github.issue.edit(
                ticket.number, body=Sections.put(ticket.body, "Details", updated)
            )
            return json.dumps({"status": "noted", "number": ticket.number, "url": ticket.url})

        while True:
            details = Sections.get(ticket.body, "Details")
            updated = self._with_note(details or "", row)
            prompt = f"Add the note to #{ticket.number}?"
            if refreshed:
                prompt = f"The ticket preview changed. {prompt}"
            result = await confirmation.run(
                prompt,
                f"# [#{ticket.number} {ticket.title}]({ticket.url})\n\n"
                f"## Details after adding the note\n\n{updated}",
                partial(apply, ticket.title, details, updated),
            )
            if result != self.PREVIEW_CHANGED:
                return result
            refreshed = True

    @staticmethod
    def _with_note(details: str, row: str) -> str:
        if row in details.splitlines():
            raise FlowError("This note is already in the ticket's Details.")
        fence = ""
        offset = 0
        for line in details.splitlines(keepends=True):
            offset += len(line)
            if match := re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line):
                marker, rest = match.groups()
                if not fence:
                    fence = marker
                elif marker.startswith(fence) and not rest.strip():
                    fence = ""
            elif not fence and line.rstrip().casefold() in {"**notes**", "### notes"}:
                before = details[:offset].rstrip("\r\n")
                after = details[offset:]
                separator = "\n" if after.startswith(("\n", "\r\n")) else "\n\n"
                return f"{before}\n\n{row}{separator}{after}".rstrip("\n")
        notes = f"**Notes**\n\n{row}"
        if fence:
            return f"{notes}\n\n{details}"
        return "\n\n".join(filter(None, (details, notes)))
