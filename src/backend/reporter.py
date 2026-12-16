"""WebReporter: bridges `fugue.core.reporting.Reporter` to SQLite persistence and WebSockets."""

from __future__ import annotations

import asyncio
from typing import Any, Literal
from uuid import uuid4

from backend.database import WebStore
from backend.event_bus import EventBus
from backend.models import (
    AnswerQuestionRequest,
    PendingQuestionRecord,
    SessionStatus,
    SessionSummary,
    StepProgress,
    utc_now_iso,
)
from fugue.core.reporting import (
    AgentFinished,
    AgentHoldChanged,
    AgentStarted,
    Answer,
    Ask,
    Chat,
    ConversationAnswer,
    ConversationQuestion,
    Event,
    Form,
    OutlineChanged,
    Output,
    PartFinished,
    PartStarted,
    PullRequestReady,
    Question,
    Reporter,
    RunFinished,
    RunResumed,
    RunStarted,
    RunStopped,
    Select,
    StepFailed,
    StepFinished,
    StepStarted,
    StopReason,
    TicketRead,
    WorktreeReady,
)
from fugue.errors import FlowStopped


def serialize_question(
    question: Question, *, session_id: str, question_id: str, thread: str = ""
) -> PendingQuestionRecord:
    """Convert any `fugue.core.reporting.Question` subclass into a web-ready record."""
    kind: Literal["ask", "select", "chat", "form"]
    options: list[str] = []
    default = ""
    selected: list[str] = []
    other: str | None = None
    placeholder = ""
    fields: list[dict[str, Any]] = []
    submit = "Submit"

    if isinstance(question, Ask):
        kind = "ask"
        options = list(question.options)
        default = question.default
        other = question.other
    elif isinstance(question, Select):
        kind = "select"
        options = list(question.options)
        selected = list(question.selected)
        other = question.other
    elif isinstance(question, Chat):
        kind = "chat"
        placeholder = question.placeholder
        default = question.default
    elif isinstance(question, Form):
        kind = "form"
        submit = question.submit
        for field in question.fields:
            sub = serialize_question(field, session_id=session_id, question_id=uuid4().hex[:8])
            fields.append(sub.model_dump())
    else:
        kind = "chat"

    return PendingQuestionRecord(
        question_id=question_id,
        session_id=session_id,
        thread=thread,
        kind=kind,
        text=question.text,
        body=question.body,
        tags=list(question.tags),
        asked_by=question.asked_by,
        options=options,
        default=default,
        selected=selected,
        other=other,
        placeholder=placeholder,
        fields=fields,
        submit=submit,
        created_at=utc_now_iso(),
    )


def deserialize_answer(payload: AnswerQuestionRequest) -> Answer:
    """Turn a browser answer payload back into `fugue.core.reporting.Answer`."""
    sub_answers = tuple(
        deserialize_answer(AnswerQuestionRequest.model_validate(item)) for item in payload.answers
    )
    return Answer(
        values=tuple(payload.values),
        other=payload.other,
        answers=sub_answers,
        typed_message=payload.typed_message,
    )


class WebReporter(Reporter):
    """Implements `fugue.core.reporting.Reporter` for live browser-driven flows."""

    can_hold = True
    has_screen = True
    keep_work_sessions = True
    conversation_input_is_direct = True

    def __init__(self, session: SessionSummary, store: WebStore, bus: EventBus) -> None:
        self.session = session
        self._store = store
        self._bus = bus
        self._pending: dict[str, asyncio.Future[Answer]] = {}
        self._closed = False
        self._logs: dict[str, list[str]] = {}

    @property
    def can_converse(self) -> bool:
        return True

    def agent_logs(self, agent: str) -> list[str]:
        return list(self._logs.get(agent, ()))

    async def report(self, event: Event) -> None:
        payload = event.model_dump(mode="json")
        kind = str(payload.get("kind", type(event).__name__.lower()))
        self._apply_event_to_summary(event)
        record = await self._store.append_event(self.session.id, kind, payload)
        await self._store.save_session(self.session)

        envelope = {
            "type": "session_event",
            "session_id": self.session.id,
            "event": record.model_dump(mode="json"),
            "session": self.session.model_dump(mode="json"),
        }
        await self._bus.publish(f"session:{self.session.id}", envelope)
        await self._bus.publish(
            "global",
            {
                "type": "session_updated",
                "session": self.session.model_dump(mode="json"),
                "event_kind": kind,
            },
        )

        # Conversation thread questions also appear in the global pending queue.
        if isinstance(event, ConversationQuestion):
            q_rec = serialize_question(
                event.question,
                session_id=self.session.id,
                question_id=event.question_id,
                thread=event.thread,
            )
            await self._store.save_question(q_rec)
            await self._publish_question(q_rec)
        elif isinstance(event, ConversationAnswer):
            ans_dict = event.answer.model_dump(mode="json") if event.answer is not None else None
            await self._store.resolve_question(event.question_id, ans_dict)
            await self._publish_question_resolved(event.question_id)

    async def ask(self, question: Question) -> Answer:
        if self._closed:
            raise FlowStopped("Session closed before question was answered.")
        question_id = uuid4().hex[:12]
        q_rec = serialize_question(
            question, session_id=self.session.id, question_id=question_id, thread=""
        )
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Answer] = loop.create_future()
        self._pending[question_id] = future

        previous_status = self.session.status
        self.session = self.session.model_copy(
            update={
                "status": SessionStatus.WAITING,
                "pending_questions": len(self._pending),
                "updated_at": utc_now_iso(),
            }
        )
        await self._store.save_question(q_rec)
        await self._store.save_session(self.session)
        await self._publish_question(q_rec)

        try:
            answer = await future
        except asyncio.CancelledError:
            await self._store.resolve_question(question_id, None)
            await self._publish_question_resolved(question_id)
            raise FlowStopped("Question cancelled.") from None
        finally:
            self._pending.pop(question_id, None)
            next_status = (
                SessionStatus.WAITING
                if self._pending
                else (
                    SessionStatus.HELD
                    if self.session.held_agents
                    else (
                        SessionStatus.RUNNING
                        if previous_status in (SessionStatus.RUNNING, SessionStatus.QUEUED)
                        else previous_status
                    )
                )
            )
            self.session = self.session.model_copy(
                update={
                    "status": next_status,
                    "pending_questions": len(self._pending),
                    "updated_at": utc_now_iso(),
                }
            )
            await self._store.save_session(self.session)

        await self._store.resolve_question(question_id, answer.model_dump(mode="json"))
        await self._publish_question_resolved(question_id)
        return answer

    def submit_answer(self, question_id: str, answer: Answer) -> bool:
        future = self._pending.get(question_id)
        if future is None or future.done():
            return False
        future.set_result(answer)
        return True

    def cancel_pending(self) -> None:
        self._closed = True
        for future in list(self._pending.values()):
            if not future.done():
                future.cancel()
        self._pending.clear()

    async def _publish_question(self, q_rec: PendingQuestionRecord) -> None:
        msg = {
            "type": "question_pending",
            "session_id": self.session.id,
            "question": q_rec.model_dump(mode="json"),
            "session": self.session.model_dump(mode="json"),
        }
        await self._bus.publish(f"session:{self.session.id}", msg)
        await self._bus.publish("global", msg)

    async def _publish_question_resolved(self, question_id: str) -> None:
        msg = {
            "type": "question_resolved",
            "session_id": self.session.id,
            "question_id": question_id,
            "session": self.session.model_dump(mode="json"),
        }
        await self._bus.publish(f"session:{self.session.id}", msg)
        await self._bus.publish("global", msg)

    def _apply_event_to_summary(self, event: Event) -> None:
        s = self.session
        updates: dict[str, Any] = {"updated_at": utc_now_iso()}
        steps = [step.model_copy(deep=True) for step in s.steps]
        active = list(s.active_agents)
        held = list(s.held_agents)
        with_logs = list(s.agents_with_logs)

        match event:
            case RunStarted():
                updates["status"] = SessionStatus.RUNNING
            case RunResumed(step=step):
                updates["status"] = SessionStatus.RUNNING
                if step:
                    updates["step"] = step
            case RunFinished():
                updates["status"] = SessionStatus.FINISHED
                active.clear()
                held.clear()
            case RunStopped(reason=reason, message=message):
                updates["status"] = (
                    SessionStatus.FAILED if reason is StopReason.FAILED else SessionStatus.STOPPED
                )
                updates["error"] = message
                active.clear()
                held.clear()
            case OutlineChanged(steps=planned):
                by_name = {item.name: item for item in steps}
                new_steps: list[StepProgress] = []
                for p in planned:
                    existing = by_name.get(p.name)
                    if existing is not None:
                        new_steps.append(existing)
                    else:
                        new_steps.append(
                            StepProgress(
                                name=p.name,
                                status="pending",
                                parts=[{"name": part, "status": "pending"} for part in p.parts],
                            )
                        )
                steps = new_steps
                updates["total_steps"] = len(steps)
            case StepStarted(step=step_name):
                updates["step"] = step_name
                found = False
                for idx, st in enumerate(steps, 1):
                    if st.name == step_name:
                        st.status = "running"
                        updates["position"] = idx
                        found = True
                        break
                if not found:
                    steps.append(StepProgress(name=step_name, status="running"))
                    updates["position"] = len(steps)
                    updates["total_steps"] = len(steps)
            case StepFinished(step=step_name, detail=detail):
                for st in steps:
                    if st.name == step_name:
                        st.status = "done"
                        st.detail = detail
                        break
            case StepFailed(step=step_name, message=message):
                updates["error"] = message
                for st in steps:
                    if st.name == step_name:
                        st.status = "failed"
                        st.detail = message
                        break
            case PartStarted(step=step_name, part=part_name):
                target = step_name or s.step
                for st in steps:
                    if st.name == target:
                        updated = False
                        for part in st.parts:
                            if part.get("name") == part_name:
                                part["status"] = "running"
                                updated = True
                                break
                        if not updated:
                            st.parts.append({"name": part_name, "status": "running"})
                        break
            case PartFinished(step=step_name, part=part_name, ok=ok, detail=detail):
                target = step_name or s.step
                for st in steps:
                    if st.name == target:
                        for part in st.parts:
                            if part.get("name") == part_name:
                                part["status"] = "done" if ok else "failed"
                                part["detail"] = detail
                                break
                        break
            case TicketRead(ticket=ticket):
                updates["ticket_title"] = ticket.title
                updates["issue_type"] = ticket.issue_type
            case WorktreeReady(path=path, branch=branch):
                updates["worktree_path"] = path
                updates["branch"] = branch
            case PullRequestReady(pull=pull):
                updates["pull_request"] = pull.number
            case AgentStarted(agent=agent):
                if agent not in active:
                    active.append(agent)
                if agent not in with_logs:
                    with_logs.append(agent)
                self._logs.setdefault(agent, [])
            case AgentFinished(agent=agent):
                if agent in active:
                    active.remove(agent)
                if agent in held:
                    held.remove(agent)
            case AgentHoldChanged(agent=agent, held=is_held):
                if is_held and agent not in held:
                    held.append(agent)
                    updates["status"] = SessionStatus.HELD
                elif not is_held and agent in held:
                    held.remove(agent)
                    if not held and not self._pending:
                        updates["status"] = SessionStatus.RUNNING
            case Output(stream="ai", agent=agent, text=text) if agent:
                if agent not in with_logs:
                    with_logs.append(agent)
                self._logs.setdefault(agent, []).append(text)

        updates["steps"] = steps
        updates["active_agents"] = active
        updates["held_agents"] = held
        updates["agents_with_logs"] = with_logs
        self.session = s.model_copy(update=updates)
