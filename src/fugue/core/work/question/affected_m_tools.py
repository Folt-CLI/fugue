"""Review the M tickets affected by a saved change of mind."""

import json
from asyncio import Lock, gather
from collections.abc import Sequence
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


class ReviewAffectedMInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(description="URL of the next actionable M in the review list.")
    action: MAction
    reason: Paragraph = Field(description="Why this action fits the saved change and the M.")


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
                return MAction.REWRITE, MAction.CLOSE
            case MState.IN_PROGRESS:
                return MAction.NOTE, MAction.FOLLOW_UP
            case MState.DONE:
                return (MAction.FOLLOW_UP,)
            case MState.NOT_PLANNED:
                return ()

    def matches(self, other: "AffectedM") -> bool:
        ignored = {"ticket": {"updated_at", "comments"}}
        return self.model_dump(exclude=ignored) == other.model_dump(exclude=ignored)


class AffectedMTicketTools:
    def __init__(self, github: Github, state: TicketState, config: WorkConfig, lock: Lock) -> None:
        self._github = github
        self._state = state
        self._config = config
        self._lock = lock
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
                "Preview one proposed action for the next M in the affected list. The developer "
                "can confirm the proposal or record Leave as is on the Question. Confirmation "
                "records agreement in Talk. This tool does not apply changes to the M.",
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
                parent = await self._recheck(entry)
                if draft.action not in entry.actions:
                    raise FlowError(f"{draft.action} is unavailable while the M is {entry.state}.")
                idea = self._listed_idea
                assert idea is not None
                details = Sections.get(parent.body, "Details") or ""
                row = QuestionBody.left_as_is_row(entry.ticket, idea.name, entry.decisions)
                preview = self._preview(parent, entry, draft, row)
                return await confirmation.run(
                    f"Review #{entry.ticket.number}?",
                    preview,
                    partial(self._confirm, entry, draft),
                    confirm="confirm action",
                    decline="leave as is",
                    on_decline=partial(self._leave_as_is, entry, details, row),
                )
        except ReviewChanged as error:
            self._pending.clear()
            return self._result(status="changed", message=str(error))
        except (ValueError, FlowError, GitHubError, RequestError) as error:
            return self._result(error=str(error))

    async def _recheck(self, previewed: AffectedM) -> Ticket:
        parent, idea, children = await self._read()
        if idea != self._listed_idea:
            raise ReviewChanged("The saved idea changed. List the affected M tickets again.")
        child = next((child for child in children if child.url == previewed.ticket.url), None)
        if child is not None:
            latest = await self._classify(child, previewed.decisions, previewed.reason)
            if previewed.matches(latest):
                assert idea is not None
                details = Sections.get(parent.body, "Details") or ""
                left, same_idea = QuestionBody.left_as_is(details, child, idea.name)
                if not left.intersection(previewed.decisions) and not (
                    same_idea and previewed.reason
                ):
                    return parent
        raise ReviewChanged(
            f"M #{previewed.ticket.number} changed. List it again and propose a fresh action "
            "if it is still actionable."
        )

    async def _confirm(self, entry: AffectedM, draft: ReviewAffectedMInput) -> str:
        await self._recheck(entry)
        idea = self._listed_idea
        assert idea is not None
        self._reviewed.add((idea.name, entry.ticket.url))
        self._pending.pop(0)
        return self._result(status="confirmed", number=entry.ticket.number, action=draft.action)

    async def _leave_as_is(self, entry: AffectedM, details: str, row: str) -> str:
        latest = await self._recheck(entry)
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
    def _preview(parent: Ticket, entry: AffectedM, draft: ReviewAffectedMInput, row: str) -> str:
        ticket = entry.ticket
        lines = [f"# [#{ticket.number} {ticket.title}]({ticket.url})", f"State **{entry.state}**"]
        if entry.decisions:
            lines.append(f"Cites retired decisions {', '.join(entry.decisions)}.")
        if entry.reason:
            lines.append(entry.reason)
        if entry.state is MState.IN_PROGRESS:
            lines.append("This M may already have work in progress. Its scope will stay as it is.")
        if draft.action is MAction.FOLLOW_UP:
            lines.append("The follow-up's units will wait until this M closes.")
        lines.extend(
            (
                f"**{draft.action}**\n\n{draft.reason}",
                "Confirm action records your choice in Talk.",
                f"Leave as is adds this entry to Question #{parent.number}'s Details:\n\n{row}",
            )
        )
        return "\n\n".join(lines)

    @staticmethod
    def _result(**value: Any) -> str:
        return json.dumps(value, ensure_ascii=False)


class ReviewChanged(FlowError):
    """An affected M or its Question changed before a review choice could take effect."""
