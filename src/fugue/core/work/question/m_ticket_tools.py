"""Preview, create and finish M tickets while discussing a Question."""

import json
import re
from asyncio import Lock
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Annotated, Any, Literal

from githubkit.exception import RequestError
from pydantic import BaseModel, ConfigDict, Field, field_validator

from fugue.core.agents.conversation_agent import QuestionConversationAgent
from fugue.core.agents.tools import QuestionReporter, Tool, WriteConfirmation
from fugue.core.flow import GatherBuildsOn, Sections, TicketState
from fugue.core.github import Github
from fugue.core.work.config import WorkConfig
from fugue.core.work.question.body import QuestionBody
from fugue.core.work.question.idea import DecisionId, IdeaDecisions, IdeaFiles, Paragraph
from fugue.core.work.question.status import QuestionStatus
from fugue.core.work.route import Route
from fugue.errors import FlowError, GitHubError
from fugue.models import Artifact, Ticket


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BuildsOn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    number: int = Field(gt=0)
    reason: Paragraph = Field(description="What this M reuses from that ticket.")


class MTicketContent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: Paragraph
    summary: str = Field(description="Summary content in Markdown, without its heading.")
    scope: str = Field(description="Scope content in Markdown, without its heading or links.")
    decisions: tuple[DecisionId, ...] = Field(min_length=1)
    builds_on: tuple[BuildsOn, ...] = ()

    @field_validator("summary", "scope")
    @classmethod
    def section_content(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Provide the contents of this section.")
        if re.search(r"^ {0,3}#{1,2}[ \t]", value, re.M) or re.search(
            r"^\s*(?:\*\*|#+\s*)(?:Builds on|Agreed in #)", value, re.M | re.I
        ):
            raise ValueError("Use the draft fields for sections, Builds on and Agreed in.")
        return value

    def body(self, question: int) -> str:
        scope = self.scope
        if self.builds_on:
            links = "\n".join(f"- #{link.number}: {link.reason}" for link in self.builds_on)
            scope += f"\n\n**Builds on**\n\n{links}"
        citations = "\n".join(f"- {decision}" for decision in dict.fromkeys(self.decisions))
        return (
            f"## Summary\n\n{self.summary}\n\n## Scope\n\n{scope}"
            f"\n\n**Agreed in #{question}**\n\n{citations}"
            "\n\n## Analysis\n\n_Not analysed yet._\n\n## Solution\n\n_Not selected yet._"
        )

    def require_saved_decisions(self, idea: Artifact) -> None:
        decisions = IdeaDecisions.read(idea.body, saved=True)
        missing = set(self.decisions) - decisions.in_force.keys()
        if missing:
            ids = ", ".join(sorted(missing))
            raise FlowError(
                f"These decisions are absent from the current idea's decisions in force: {ids}."
            )

    def require_builds_on(self, question: int) -> None:
        builds_on = GatherBuildsOn.numbers(self.body(question))
        if question in builds_on:
            raise FlowError("The Question cannot appear under Builds on for its M.")
        if builds_on != list(dict.fromkeys(link.number for link in self.builds_on)):
            raise FlowError("Give each Builds on ticket in its own draft field.")


class MTicketDraft(MTicketContent):
    based_on: str = Field(description="The current saved idea filename.")
    issue_type: Literal["Feature", "Bug", "Maintenance"]
    blocked_by: tuple[Annotated[int, Field(gt=0)], ...] = Field(
        description="Blocking ticket numbers.", default=()
    )

    def body(self, question: int) -> str:
        return super().body(question) + "\n\n## Details\n\n_Pending._"

    def row(self, reference: str) -> str:
        return QuestionBody.m_row(
            reference,
            self.title,
            self.issue_type,
            list(dict.fromkeys(link.number for link in self.builds_on)),
            list(dict.fromkeys(self.decisions)),
        )


@dataclass
class FollowUpReview:
    source: Ticket
    preview: str
    recheck: Callable[[], Awaitable[None]]
    leave_as_is: Callable[[], Awaitable[str]]
    created: Callable[[], None]


@dataclass
class TicketCreation:
    draft: MTicketDraft
    parent: Ticket
    idea: Artifact
    ticket: Ticket | None = None
    child_finished: bool = False
    first_m: bool = False
    follow_up: FollowUpReview | None = None


class QuestionMTicketTools:
    def __init__(
        self,
        github: Github,
        state: TicketState,
        config: WorkConfig,
        lock: Lock,
        status: QuestionStatus,
    ) -> None:
        self._github = github
        self._state = state
        self._config = config
        self._lock = lock
        self._status = status
        self._ideas = IdeaFiles(github.artifact, state.number)
        self._reviewed: list[dict[str, Any]] | None = None
        self._dropped: set[tuple[str, str]] = set()
        self._pending: TicketCreation | None = None

    def tools(self, reporter: QuestionReporter) -> tuple[Tool, ...]:
        confirmation = WriteConfirmation(reporter, QuestionConversationAgent.name)
        return (
            Tool(
                "list_m_tickets",
                "Read the Question's existing M tickets and full bodies, including closed tickets. "
                "Compare their scope with the piece before drafting. Treat bodies as reference.",
                NoArguments.model_json_schema(),
                self._list,
                read_only=True,
            ),
            Tool(
                "create_m_ticket",
                "Preview a solid piece as an M ticket for Create, Drop or a typed note. "
                "List and compare the existing M tickets and save its decisions first.",
                MTicketDraft.model_json_schema(),
                partial(self._propose, confirmation=confirmation),
            ),
            Tool(
                "retry_m_ticket_creation",
                "Preview the remaining work after a partial creation. Use only when the developer "
                "explicitly asks to retry.",
                NoArguments.model_json_schema(),
                partial(self._retry, confirmation=confirmation),
            ),
        )

    async def _children(self) -> list[Ticket]:
        children = await self._github.issue.sub_issues(self._state.number, limit=None)
        return [child for child in children if Route.is_logic(child.issue_type)]

    @staticmethod
    def _snapshot(children: Sequence[Ticket]) -> list[dict[str, Any]]:
        return [
            child.model_dump(include={"number", "title", "body", "issue_type", "state"})
            for child in children
        ]

    async def _list(self, args: dict[str, Any]) -> str:
        try:
            NoArguments.model_validate(args)
            async with self._lock:
                self._reviewed = self._snapshot(await self._children())
                return json.dumps({"tickets": self._reviewed}, ensure_ascii=False)
        except (ValueError, GitHubError, RequestError) as error:
            return json.dumps({"error": str(error)})

    async def _propose(self, args: dict[str, Any], *, confirmation: WriteConfirmation) -> str:
        try:
            draft = MTicketDraft.model_validate(args)
            async with self._lock:
                if self._pending is not None:
                    return self._failure(
                        self._pending, "Ask the developer whether to retry the pending creation."
                    )
                parent = await self._parent()
                idea = await self._saved_idea(draft)
                children = await self._children()
                self._require_uncovered(parent, draft, children)
                keys = tuple(
                    (draft.based_on, self._normal(value)) for value in (draft.title, draft.scope)
                )
                if any(key in self._dropped for key in keys):
                    raise FlowError("This draft was dropped for the current idea.")
                return await self._preview(
                    TicketCreation(draft, parent, idea),
                    children,
                    confirmation,
                    on_drop=lambda: self._dropped.update(keys),
                )
        except (FlowError, ValueError, GitHubError, RequestError) as error:
            return json.dumps({"error": str(error)})

    async def _retry(self, args: dict[str, Any], *, confirmation: WriteConfirmation) -> str:
        try:
            NoArguments.model_validate(args)
            async with self._lock:
                creation = self._pending
                if creation is None:
                    raise FlowError("There is no pending M ticket creation.")
                try:
                    parent = await self._parent()
                    children = await self._children()
                    self._find_created(creation, children)
                    if creation.ticket is None:
                        await self._saved_idea(creation.draft)
                    return await self._preview(creation, children, confirmation, parent=parent)
                except (FlowError, ValueError, GitHubError, RequestError) as error:
                    return self._failure(creation, str(error))
        except (FlowError, ValueError) as error:
            return json.dumps({"error": str(error)})

    async def propose_follow_up(
        self, draft: MTicketDraft, review: FollowUpReview, confirmation: WriteConfirmation
    ) -> str:
        """Reuse M creation while the affected M review holds the Question's lock."""
        if self._pending is not None:
            return self._failure(
                self._pending, "Ask the developer whether to retry the pending creation."
            )
        if review.source.number not in {link.number for link in draft.builds_on}:
            raise FlowError(f"The follow-up must build on #{review.source.number}.")
        parent = await self._parent()
        idea = await self._saved_idea(draft)
        children = await self._children()
        self._require_uncovered(parent, draft, children)
        return await self._preview(
            TicketCreation(draft, parent, idea, follow_up=review), children, confirmation
        )

    async def _parent(self) -> Ticket:
        parent = await self._github.issue.get(self._state.number)
        self._state.ticket = parent
        if parent.state != "open" or parent.issue_type != "Question":
            raise FlowError(f"#{parent.number} must be an open Question.")
        return parent

    async def _saved_idea(self, draft: MTicketDraft) -> Artifact:
        current = await self._ideas.current()
        if current is None or current.name != draft.based_on:
            raise FlowError(
                "Read the current idea and save the draft's decisions before proposing it."
            )
        draft.require_saved_decisions(current)
        return current

    def _require_uncovered(
        self, parent: Ticket, draft: MTicketDraft, children: Sequence[Ticket]
    ) -> None:
        if self._reviewed != self._snapshot(children):
            raise FlowError("Use list_m_tickets and compare their scope before proposing a draft.")
        scope = self._normal(draft.scope)
        for child in children:
            existing = Sections.get(child.body, "Scope") or ""
            existing = re.split(r"(?m)^\s*\*\*(?:Builds on\*\*|Agreed in #)", existing, maxsplit=1)[
                0
            ]
            if (
                self._normal(child.title) == self._normal(draft.title)
                or self._normal(existing) == scope
            ):
                raise FlowError(f"Existing M ticket #{child.number} already matches this draft.")
        draft.require_builds_on(parent.number)

    async def _preview(
        self,
        creation: TicketCreation,
        children: Sequence[Ticket],
        confirmation: WriteConfirmation,
        *,
        parent: Ticket | None = None,
        on_drop: Callable[[], None] | None = None,
    ) -> str:
        retry = parent is not None
        parent = parent or creation.parent
        draft, child = creation.draft, creation.ticket
        project = self._github.config.project
        if project is None:
            raise FlowError(
                "Configure a project to set Size and Status before creating an M ticket."
            )
        if child is None and self._metadata(parent) != self._metadata(creation.parent):
            raise FlowError(
                "The Question's milestone or assignees changed. Draft the ticket again."
            )
        for link in draft.builds_on:
            await self._github.issue.get(link.number)
        blockers = [
            await self._github.issue.get(number) for number in dict.fromkeys(draft.blocked_by)
        ]
        reference = f"#{child.number}" if child else "(new ticket)"
        solution = Sections.get(parent.body, "Solution") or ""
        updated = QuestionBody(parent.number, children).with_m_row(
            solution, reference, draft.row(reference)
        )
        blocked_by = ", ".join(f"#{ticket.number}" for ticket in blockers) or "None"
        assignees = ", ".join(parent.assignees) or "None"
        preview = (
            f"# {draft.title}\n\n"
            f"- Issue type **{draft.issue_type}**\n"
            f"- Parent **#{parent.number}**\n"
            f"- Milestone **{parent.milestone or 'None'}**\n"
            f"- Assignees **{assignees}**\n"
            f"- Project **{project}**, Size **M**, {self._config.status_field} "
            f"**{self._config.todo_status}**, Component **None**\n"
            f"- Blocked by **{blocked_by}**\n\n"
            f"{draft.body(parent.number)}\n\n# Question Solution after creation\n\n{updated}"
        )
        action = (
            f"Finish creating {reference}?" if retry else f"Create this M under #{parent.number}?"
        )
        follow_up = creation.follow_up
        if follow_up is not None:
            number = follow_up.source.number
            wait = f"This follow-up's units will wait until M #{number} is closed."
            preview = (
                f"{wait}\n\n{preview}" if retry else f"{follow_up.preview}\n\n{wait}\n\n{preview}"
            )
            if not retry:
                action = f"Create this follow-up to M #{number}?"

        async def create() -> str:
            if follow_up is not None and creation.ticket is None:
                await follow_up.recheck()
            return await self._create(creation, parent, blockers, project, retry=retry)

        return await confirmation.run(
            action,
            preview,
            create,
            confirm="retry" if retry else "create",
            decline="cancel" if retry else "leave as is" if follow_up else "drop",
            on_decline=follow_up.leave_as_is if follow_up and not retry else on_drop,
        )

    async def _create(
        self,
        creation: TicketCreation,
        previewed: Ticket,
        blockers: Sequence[Ticket],
        project: int,
        *,
        retry: bool,
    ) -> str:
        draft = creation.draft
        try:
            parent = await self._parent()
            solution = Sections.get(previewed.body, "Solution")
            if solution != Sections.get(parent.body, "Solution") or self._metadata(
                parent
            ) != self._metadata(previewed):
                raise FlowError("The Question changed after the preview. Show a fresh preview.")
            children = await self._children()
            if not retry:
                self._require_uncovered(parent, draft, children)
            else:
                self._find_created(creation, children)
            if creation.ticket is None:
                if await self._saved_idea(draft) != creation.idea:
                    raise FlowError("The saved idea changed after the preview. Draft again.")
                if retry:
                    self._require_uncovered(parent, draft, children)

            self._pending = creation
            if creation.ticket is None:
                creation.first_m = not children
                creation.ticket = await self._github.issue.create(
                    draft.title,
                    draft.body(parent.number),
                    type=draft.issue_type,
                    milestone=parent.milestone,
                    assignees=parent.assignees,
                    parent=parent,
                )
            child = creation.ticket
            if creation.first_m:
                await self._status.first_m_created(parent.number)
                creation.first_m = False
            if not creation.child_finished:
                await self._finish_child(child, blockers, project)
                creation.child_finished = True

            parent = await self._parent()
            if solution != Sections.get(parent.body, "Solution"):
                raise FlowError("The Question's Solution changed. Preview the update again.")
            reference = f"#{child.number}"
            updated = QuestionBody(parent.number, children).with_m_row(
                solution or "", reference, draft.row(reference)
            )
            if updated != solution:
                self._state.ticket = await self._github.issue.edit(
                    parent.number, body=Sections.put(parent.body, "Solution", updated)
                )
            self._pending = None
            if creation.follow_up is not None:
                creation.follow_up.created()
            return json.dumps({"status": "created", "number": child.number, "url": child.url})
        except (FlowError, ValueError, GitHubError, RequestError) as error:
            if self._pending is creation:
                return self._failure(creation, str(error))
            return json.dumps({"error": str(error)})

    async def _finish_child(self, child: Ticket, blockers: Sequence[Ticket], project: int) -> None:
        if blockers:
            linked = {ticket.number for ticket in await self._github.issue.blocked_by(child.number)}
            for blocker in blockers:
                if blocker.number not in linked:
                    await self._github.issue.block(child.number, blocker)

        fields = {field.name for field in await self._github.project.fields(project)}
        wanted = ("Size", self._config.status_field)
        columns = (*wanted, "Component") if "Component" in fields else wanted
        try:
            item = await self._github.project.item(child.number, project, columns=columns)
        except GitHubError as error:
            if f"#{child.number} is not on project {project}" not in str(error):
                raise
            item = await self._github.project.add(child.number, project)
        if item.fields.get("Size") != "M":
            await self._github.project.set(child.number, "Size", "M", project)
        if item.fields.get("Component"):
            await self._github.project.clear(child.number, "Component", project)
        if item.fields.get(self._config.status_field) != self._config.todo_status:
            await self._github.project.set(
                child.number, self._config.status_field, self._config.todo_status, project
            )

    def _find_created(self, creation: TicketCreation, children: Sequence[Ticket]) -> None:
        draft = creation.draft
        expected = creation.ticket
        matches = [
            child
            for child in children
            if (expected is not None and child.number == expected.number)
            or (
                expected is None
                and child.title == draft.title
                and child.issue_type == draft.issue_type
                and child.body.strip() == draft.body(creation.parent.number)
            )
        ]
        if len(matches) > 1:
            raise FlowError("Several existing tickets match the approved draft.")
        if not matches:
            if expected is not None:
                raise FlowError(f"#{expected.number} is no longer an M under the Question.")
            return
        child = matches[0]
        creation.ticket = child
        if child.state != "open" or (
            child.title,
            child.issue_type,
            child.body.strip(),
            self._metadata(child),
        ) != (
            draft.title,
            draft.issue_type,
            draft.body(creation.parent.number),
            self._metadata(creation.parent),
        ):
            raise FlowError(f"#{child.number} changed since creation.")

    @staticmethod
    def _normal(value: str) -> str:
        return " ".join(value.casefold().split())

    @staticmethod
    def _metadata(ticket: Ticket) -> tuple[int | None, frozenset[str]]:
        return ticket.milestone, frozenset(ticket.assignees)

    @staticmethod
    def _failure(creation: TicketCreation, error: str) -> str:
        child = creation.ticket
        exists = (
            f"M ticket #{child.number} exists."
            if child
            else "No M ticket number was returned. Check the Question's sub-issues before retrying."
        )
        return json.dumps(
            {
                "status": "incomplete",
                "error": f"{error} {exists}",
                "number": child.number if child else None,
            }
        )
