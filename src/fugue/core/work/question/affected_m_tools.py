"""Review the M tickets affected by a saved change of mind."""

import json
from asyncio import Lock, gather
from collections.abc import Awaitable, Callable, Sequence
from datetime import date
from enum import StrEnum
from functools import partial
from typing import Any

from githubkit.exception import RequestError
from pydantic import BaseModel, ConfigDict, Field

from fugue.core.agents.conversation_agent import QuestionConversationAgent
from fugue.core.agents.tools import QuestionReporter, Tool, WriteConfirmation
from fugue.core.flow import Sections, TicketState
from fugue.core.github import Github
from fugue.core.work.config import WorkConfig
from fugue.core.work.question.body import QuestionBody
from fugue.core.work.question.context import QuestionMTicket
from fugue.core.work.question.idea import IdeaDecisions, IdeaDraft, IdeaFiles, Paragraph
from fugue.core.work.question.m_ticket_tools import (
    FollowUpReview,
    MTicketContent,
    MTicketDraft,
    QuestionMTicketTools,
)
from fugue.core.work.route import Route
from fugue.errors import FlowError, GitHubError
from fugue.models import Artifact, Ticket


class AdditionalAffectedM(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(description="URL of an M under this Question.")
    reason: Paragraph = Field(description="How the saved change affects this M.")


class ListAffectedMInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    additional: list[AdditionalAffectedM] = Field(default_factory=list)


class MState(StrEnum):
    NOT_STARTED = "Not started"
    IN_PROGRESS = "In progress"
    DONE = "Done"
    NOT_PLANNED = "Closed as not planned"


class MAction(StrEnum):
    REWRITE = "Rewrite"
    CLOSE = "Close as not planned"
    NOTE = "Add a note"
    FOLLOW_UP = "Create a follow-up M"
    LEAVE = "Leave as is"


class ReviewAffectedMInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(description="URL of the next actionable M in the review list.")
    action: MAction
    reason: Paragraph = Field(description="Why this action fits the saved change and the M.")
    rewrite: MTicketContent | None = Field(
        default=None, description="Revised title, Summary, Scope and references for a rewrite."
    )
    note: Paragraph | None = Field(
        default=None, description="The note to add to an in-progress M's Details."
    )
    follow_up: MTicketDraft | None = Field(
        default=None, description="Draft of the new M, including the affected M under Builds on."
    )


class AffectedM(BaseModel):
    ticket: Ticket
    state: MState
    status: str | None
    status_error: str | None
    decisions: list[str]
    reason: str | None

    @property
    def actions(self) -> tuple[MAction, ...]:
        match self.state:
            case MState.NOT_STARTED:
                return MAction.REWRITE, MAction.CLOSE, MAction.LEAVE
            case MState.IN_PROGRESS:
                return MAction.NOTE, MAction.FOLLOW_UP, MAction.LEAVE
            case MState.DONE:
                return MAction.FOLLOW_UP, MAction.LEAVE
            case MState.NOT_PLANNED:
                return ()

    def matches(self, other: "AffectedM", *, allow_body_edit: bool = False) -> bool:
        ignored = {"ticket": {"updated_at", "comments"}}
        if allow_body_edit:
            ignored["ticket"].update(("title", "body"))
        return self.model_dump(exclude=ignored) == other.model_dump(exclude=ignored)


class AffectedMTicketTools:
    def __init__(
        self,
        github: Github,
        state: TicketState,
        config: WorkConfig,
        lock: Lock,
        m_tickets: QuestionMTicketTools,
    ) -> None:
        self._github = github
        self._state = state
        self._config = config
        self._lock = lock
        self._m_tickets = m_tickets
        self._ideas = IdeaFiles(github.artifact, state.number)
        self._recently_retired: set[str] = set()
        self._additional: dict[str, str] = {}
        self._reviewed: set[tuple[str, str]] = set()
        self._raised: set[tuple[str, str]] = set()
        self._listed_idea: Artifact | None = None
        self._pending: list[AffectedM] = []

    def idea_saved(self, draft: IdeaDraft) -> None:
        self._recently_retired.update(draft.dropped_decisions)
        self._recently_retired.update(
            decision.replaces for decision in draft.new_decisions if decision.replaces
        )
        self._additional.clear()
        self._pending.clear()
        self._listed_idea = None

    def tools(self, reporter: QuestionReporter) -> tuple[Tool, ...]:
        confirmation = WriteConfirmation(reporter, QuestionConversationAgent.name)
        return (
            Tool(
                "list_affected_m_tickets",
                "List the M tickets affected by saved changes, in state order. Include additional "
                "M tickets by URL with a reason. Show the full list before reviewing actions.",
                ListAffectedMInput.model_json_schema(),
                self.list_affected,
                read_only=True,
            ),
            Tool(
                "review_affected_m_ticket",
                "Preview and apply one action for the next M in the affected list only if the "
                "developer confirms. Use Close as not planned when the unstarted piece was "
                "dropped. The developer can also record Leave as is on the Question.",
                ReviewAffectedMInput.model_json_schema(),
                partial(self._propose, confirmation=confirmation),
            ),
        )

    async def list_affected(self, args: dict[str, Any]) -> str:
        try:
            query = ListAffectedMInput.model_validate(args)
            async with self._lock:
                parent, idea, children = await self._read()
                additions = {entry.url: entry.reason for entry in query.additional}
                unknown = additions.keys() - {child.url for child in children}
                if unknown:
                    urls = ", ".join(sorted(unknown))
                    raise FlowError(
                        f"Only M tickets under the Question can be added. Check {urls}."
                    )
                if self._listed_idea != idea:
                    self._additional.clear()
                self._additional.update(additions)
                affected = await self._affected(parent, idea, children)
                self._raised.update(
                    (entry.ticket.url, key) for entry in affected for key in entry.decisions
                )
                self._listed_idea = idea
                self._pending = [entry for entry in affected if entry.actions]
                return self._result(
                    tickets=[
                        entry.model_dump(mode="json", exclude={"ticket"})
                        | {
                            "ticket": entry.ticket.model_dump(
                                include={"number", "title", "url", "issue_type"}
                            ),
                            "actions": list(entry.actions),
                        }
                        for entry in affected
                    ]
                )
        except (ValueError, FlowError, GitHubError, RequestError) as error:
            return self._result(error=str(error))

    async def _read(self) -> tuple[Ticket, Artifact | None, Sequence[Ticket]]:
        parent, idea, children = await gather(
            self._github.issue.get(self._state.number),
            self._ideas.current(),
            self._github.issue.sub_issues(self._state.number, limit=None),
        )
        self._state.ticket = parent
        if parent.issue_type != "Question" or parent.state != "open":
            raise FlowError(f"#{parent.number} must be an open Question.")
        return parent, idea, [child for child in children if Route.is_logic(child.issue_type)]

    async def _affected(
        self, parent: Ticket, idea: Artifact | None, children: Sequence[Ticket]
    ) -> list[AffectedM]:
        if idea is None:
            return []
        retired = IdeaDecisions.read(idea.body, saved=True).retired
        if not retired:
            return []
        details = Sections.get(parent.body, "Details") or ""
        candidates = []
        for child in children:
            if (idea.name, child.url) in self._reviewed:
                continue
            left, same_idea = QuestionBody.left_as_is(details, child, idea.name)
            decisions = [
                key
                for key in QuestionBody.decision_ids(parent.number, child.body)
                if key in retired
                and key not in left
                and (
                    child.state == "open"
                    or key in self._recently_retired
                    or (child.url, key) in self._raised
                )
            ]
            reason = None if same_idea else self._additional.get(child.url)
            if decisions or reason:
                candidates.append(self._classify(child, decisions, reason))
        affected = await gather(*candidates)
        return sorted(affected, key=lambda entry: tuple(MState).index(entry.state))

    async def _classify(
        self, ticket: Ticket, decisions: list[str], reason: str | None
    ) -> AffectedM:
        config = self._config
        child = await QuestionMTicket.read(self._github, config.status_field, ticket)
        status = (child.status or "").casefold()
        if ticket.state == "closed" and ticket.state_reason == "not_planned":
            state = MState.NOT_PLANNED
        elif status == config.done_status.casefold() or (
            ticket.state == "closed" and ticket.state_reason == "completed"
        ):
            state = MState.DONE
        elif ticket.state == "closed":
            state = MState.NOT_PLANNED
        elif status == config.todo_status.casefold() and not await self._github.issue.sub_issues(
            ticket.number, limit=1
        ):
            state = MState.NOT_STARTED
        else:
            state = MState.IN_PROGRESS
        return AffectedM(
            ticket=ticket,
            state=state,
            status=child.status,
            status_error=child.status_error,
            decisions=decisions,
            reason=reason,
        )

    async def _propose(self, args: dict[str, Any], *, confirmation: WriteConfirmation) -> str:
        try:
            draft = ReviewAffectedMInput.model_validate(args)
            async with self._lock:
                if not self._pending or self._pending[0].ticket.url != draft.url:
                    raise FlowError(
                        "Use list_affected_m_tickets, then review its first actionable M."
                    )
                entry = self._pending[0]
                parent, entry, children = await self._recheck(entry)
                if draft.action not in entry.actions:
                    raise FlowError(f"{draft.action} is unavailable while the M is {entry.state}.")
                idea = self._listed_idea
                assert idea is not None
                if draft.action is MAction.REWRITE:
                    if draft.rewrite is None:
                        raise FlowError("Provide the proposed rewrite.")
                    return await self._rewrite(parent, entry, children, draft, idea, confirmation)
                preview, row = self._preview(parent, entry, draft, idea)
                details = Sections.get(parent.body, "Details") or ""
                leave = partial(self._leave_as_is, entry, details, row)
                if draft.action is MAction.LEAVE:
                    return await confirmation.run(
                        f"Leave M #{entry.ticket.number} as is?",
                        preview,
                        leave,
                        confirm="leave as is",
                        decline="cancel",
                    )
                if draft.action is MAction.FOLLOW_UP:
                    if draft.follow_up is None:
                        raise FlowError("Provide the follow-up M draft.")

                    async def recheck() -> None:
                        if self._listed_idea != idea:
                            raise ReviewChanged(
                                "The saved idea changed. Draft the follow-up again."
                            )
                        await self._recheck(entry)

                    return await self._m_tickets.propose_follow_up(
                        draft.follow_up,
                        FollowUpReview(
                            source=entry.ticket,
                            preview=preview,
                            recheck=recheck,
                            leave_as_is=leave,
                            created=partial(self._finish_review, entry, idea),
                        ),
                        confirmation,
                    )
                return await self._preview_ticket_action(
                    entry, draft, idea, preview, leave, confirmation
                )
        except ReviewChanged as error:
            self._pending.clear()
            return self._result(status="changed", message=str(error))
        except (ValueError, FlowError, GitHubError, RequestError) as error:
            return self._result(error=str(error))

    async def _recheck(
        self, previewed: AffectedM, *, allow_body_edit: bool = False
    ) -> tuple[Ticket, AffectedM, Sequence[Ticket]]:
        parent, idea, children = await self._read()
        if idea != self._listed_idea:
            raise ReviewChanged("The saved idea changed. List the affected M tickets again.")
        child = next((child for child in children if child.url == previewed.ticket.url), None)
        if child is not None:
            # Membership comes from the sub-issues list. Read the live body from the issue itself.
            fresh = await self._github.issue.get(child.number)
            latest = await self._classify(fresh, previewed.decisions, previewed.reason)
            same_citations = QuestionBody.decision_ids(
                parent.number, previewed.ticket.body
            ) == QuestionBody.decision_ids(parent.number, fresh.body)
            if same_citations and previewed.matches(latest, allow_body_edit=allow_body_edit):
                assert idea is not None
                details = Sections.get(parent.body, "Details") or ""
                left, same_idea = QuestionBody.left_as_is(details, child, idea.name)
                if not left.intersection(previewed.decisions) and not (
                    same_idea and previewed.reason
                ):
                    return parent, latest, children
        raise ReviewChanged(
            f"M #{previewed.ticket.number} changed. List it again and propose a fresh action "
            "if it is still actionable."
        )

    async def _rewrite(
        self,
        parent: Ticket,
        entry: AffectedM,
        children: Sequence[Ticket],
        draft: ReviewAffectedMInput,
        idea: Artifact,
        confirmation: WriteConfirmation,
    ) -> str:
        rewrite = draft.rewrite
        assert rewrite is not None
        rewrite.require_saved_decisions(idea)
        rewrite.require_builds_on(parent.number)
        if any(link.number == entry.ticket.number for link in rewrite.builds_on):
            raise FlowError("An M cannot build on itself.")
        for link in rewrite.builds_on:
            await self._github.issue.get(link.number)

        refreshed = False

        async def apply(updated: str, solution: str, new_solution: str) -> str:
            nonlocal parent, entry, children, refreshed
            parent, latest, children = await self._recheck(entry, allow_body_edit=True)
            if not entry.matches(latest) or solution != (
                Sections.get(parent.body, "Solution") or ""
            ):
                entry = latest
                self._pending[0] = latest
                refreshed = True
                return self._result(status="preview_changed")
            number = latest.ticket.number
            await self._github.issue.edit(number, title=rewrite.title, body=updated)
            self._finish_review(entry, idea)
            if new_solution != solution:
                try:
                    await self._update_question_solution(parent.number, solution, new_solution)
                except (GitHubError, RequestError, FlowError) as error:
                    return self._result(
                        status="rewritten",
                        number=number,
                        error=f"M #{number} was rewritten. Its Question's table could "
                        f"not be updated: {error}",
                    )
            return self._result(status="rewritten", number=number)

        while True:
            ticket = entry.ticket
            proposal = rewrite.body(parent.number)
            updated = ticket.body
            for section in ("Summary", "Scope", "Analysis", "Solution"):
                updated = Sections.put(updated, section, Sections.get(proposal, section) or "")
            row = QuestionBody.m_row(
                f"#{ticket.number}",
                rewrite.title,
                ticket.issue_type,
                list(dict.fromkeys(link.number for link in rewrite.builds_on)),
                list(dict.fromkeys(rewrite.decisions)),
            )
            solution = Sections.get(parent.body, "Solution") or ""
            new_solution = QuestionBody(parent.number, children).with_m_row(
                solution, f"#{ticket.number}", row, replace=True
            )
            preview, leave_row = self._preview(parent, entry, draft, idea)
            preview += (
                f"\n\n# Before — {ticket.title}\n\n{ticket.body}"
                f"\n\n# After — {rewrite.title}\n\n{updated}"
            )
            if new_solution != solution:
                preview += f"\n\n# Question Solution after the rewrite\n\n{new_solution}"
            details = Sections.get(parent.body, "Details") or ""
            question = f"Rewrite M #{ticket.number}?"
            if refreshed:
                question = f"The preview changed. {question}"

            result = await confirmation.run(
                question,
                preview,
                partial(apply, updated, solution, new_solution),
                confirm="confirm action",
                decline="leave as is",
                on_decline=partial(self._leave_as_is, entry, details, leave_row),
            )
            if json.loads(result)["status"] != "preview_changed":
                return result

    async def _update_question_solution(self, number: int, before: str, after: str) -> None:
        parent = await self._github.issue.get(number)
        self._state.ticket = parent
        if (Sections.get(parent.body, "Solution") or "") != before:
            raise FlowError("The Question's Solution changed after the preview.")
        self._state.ticket = await self._github.issue.edit(
            number, body=Sections.put(parent.body, "Solution", after)
        )

    async def _preview_ticket_action(
        self,
        entry: AffectedM,
        draft: ReviewAffectedMInput,
        idea: Artifact,
        preview: str,
        leave: Callable[[], Awaitable[str]],
        confirmation: WriteConfirmation,
    ) -> str:
        ticket = entry.ticket
        note_body: str | None = None
        if draft.action is MAction.NOTE:
            if draft.note is None:
                raise FlowError("Provide the note to add.")
            details = Sections.get(ticket.body, "Details") or ""
            if details.strip() == "_Pending._":
                details = ""
            row = f"- {date.today().isoformat()} (Question #{self._state.number}): {draft.note}"
            if row in details.splitlines():
                raise FlowError("This note is already in the M's Details.")
            lines = details.splitlines()
            if "**Notes**" in lines:
                position = lines.index("**Notes**") + 1
                lines[position:position] = ["", row]
                updated = "\n".join(lines)
            else:
                updated = "\n\n".join(filter(None, (details, "**Notes**", row)))
            note_body = Sections.put(ticket.body, "Details", updated)
            preview += f"\n\n# Details after adding the note\n\n{updated}"

        async def apply() -> str:
            await self._recheck(entry)
            if note_body is not None:
                await self._github.issue.edit(ticket.number, body=note_body)
                status = "noted"
            else:
                await self._github.issue.close(ticket.number, not_planned=True)
                status = "closed_as_not_planned"
            self._finish_review(entry, idea)
            return self._result(status=status, number=ticket.number)

        return await confirmation.run(
            f"{draft.action} for M #{ticket.number}?",
            preview,
            apply,
            confirm="confirm action",
            decline="leave as is",
            on_decline=leave,
        )

    def _finish_review(self, entry: AffectedM, idea: Artifact) -> None:
        self._reviewed.add((idea.name, entry.ticket.url))
        if self._listed_idea == idea:
            self._pending = [
                pending for pending in self._pending if pending.ticket.url != entry.ticket.url
            ]

    async def _leave_as_is(self, entry: AffectedM, details: str, row: str) -> str:
        latest, _, _ = await self._recheck(entry)
        if (Sections.get(latest.body, "Details") or "") != details:
            raise ReviewChanged("The Question's Details changed after the preview.")
        existing = "" if details.strip() == "_Pending._" else details
        updated = "\n\n".join(filter(None, (existing, row)))
        self._state.ticket = await self._github.issue.edit(
            latest.number, body=Sections.put(latest.body, "Details", updated)
        )
        self._pending.pop(0)
        return self._result(status="left_as_is", number=entry.ticket.number)

    @staticmethod
    def _preview(
        parent: Ticket, entry: AffectedM, draft: ReviewAffectedMInput, idea: Artifact
    ) -> tuple[str, str]:
        ticket = entry.ticket
        lines = [f"# [#{ticket.number} {ticket.title}]({ticket.url})", f"State **{entry.state}**"]
        if entry.decisions:
            lines.append(f"Cites retired decisions {', '.join(entry.decisions)}.")
        if entry.reason:
            lines.append(entry.reason)
        if entry.state is MState.IN_PROGRESS:
            lines.append("This M may already have work in progress. Its scope will stay as it is.")
        row = QuestionBody.left_as_is_row(entry.ticket, idea.name, entry.decisions)
        lines.extend(
            (
                f"**{draft.action}**\n\n{draft.reason}",
                f"Leave as is adds this entry to Question #{parent.number}'s Details:\n\n{row}",
            )
        )
        return "\n\n".join(lines), row

    @staticmethod
    def _result(**value: Any) -> str:
        return json.dumps(value, ensure_ascii=False)


class ReviewChanged(FlowError):
    """An affected M or its Question changed before a review choice could take effect."""
