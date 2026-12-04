"""Turn taking with an agent session, alongside the rest of a run."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Self
from uuid import uuid4

from fugue.core.agents.adapter import AgentAdapter, AgentSession, InterruptTimeout, Reply
from fugue.core.agents.job import Job
from fugue.core.reporting import (
    Answer,
    Ask,
    Chat,
    ConversationAnswer,
    ConversationEnded,
    ConversationInterrupt,
    ConversationMessage,
    ConversationMessagesDelivered,
    ConversationOpened,
    ConversationOutput,
    ConversationQuestion,
    ConversationReply,
    ConversationReporter,
    Form,
    Question,
    Select,
    ToolAction,
)
from fugue.core.reporting.questions import WRITE_CONFIRMATION
from fugue.errors import AgentError, FlowError


@dataclass
class _PendingQuestion:
    event: ConversationQuestion
    answer: asyncio.Future[Answer | None]


class ConversationThread:
    """Owns a session and delivers messages in turns on a separate task.

    Use the run's reporter to keep thread events in its local record. Call end when the
    thread is no longer needed so the session is closed.
    """

    def __init__(self, name: str, session: AgentSession, reporter: ConversationReporter) -> None:
        self._name = name
        self._session = session
        self._reporter = reporter
        self._waiting: list[ConversationMessage | str] = []
        self._ready = asyncio.Event()
        self._replying = False
        self._ending = False
        self._interruption: asyncio.Task[None] | None = None
        self._question: _PendingQuestion | None = None
        self._reopen: Callable[[], Awaitable[AgentSession]] | None = None
        self._history: list[dict[str, object]] = []
        self._turn_output: list[str] = []
        self._turn_questions: list[ConversationQuestion | ConversationAnswer] = []
        self._restore_history = False
        self._flow_inputs: (
            asyncio.Queue[ConversationQuestion | ConversationReply | ConversationEnded] | None
        ) = None
        self._worker = asyncio.create_task(self._run())

    @classmethod
    async def open(
        cls,
        adapter: AgentAdapter,
        job: Job,
        reporter: ConversationReporter,
        *,
        recover: bool = False,
    ) -> Self:
        """Open a session and route its text and tool output to the thread."""
        turn_output: list[str] = []

        async def show(
            text: str,
            tool: ToolAction | None = None,
            *,
            on_page: bool = True,
            in_thread: bool = True,
        ) -> None:
            if not in_thread:
                return
            if recover:
                turn_output.append(text)
            await reporter.report(ConversationOutput(thread=job.name, text=text, tool=tool))

        async def open_session() -> AgentSession:
            return await adapter.open(job, show)

        thread = cls(job.name, await open_session(), reporter)
        if recover:
            thread._reopen = open_session
            thread._turn_output = turn_output
        return thread

    @property
    def ended(self) -> bool:
        return self._worker.done()

    @property
    def accepting_messages(self) -> bool:
        return not self._ending

    async def converse(
        self,
        purpose: str,
        read: Callable[[ConversationQuestion | ConversationReply], Awaitable[str]] | None,
    ) -> None:
        """Start with the flow's purpose and wait for the developer to end the thread.

        With no reader, the interface sends replies and answers to the thread directly.
        """
        if self._flow_inputs is not None or self._ending:
            raise FlowError("The conversation thread cannot start another flow conversation.")
        inputs: asyncio.Queue[ConversationQuestion | ConversationReply | ConversationEnded] = (
            asyncio.Queue()
        )
        self._flow_inputs = inputs
        try:
            self._waiting.insert(
                0,
                "The flow has opened this conversation for the following purpose. "
                "Speak to the developer first and help them talk it through. "
                "The flow waits until the developer ends the conversation.\n\n"
                f"{purpose}",
            )
            await self._reporter.report(ConversationOpened(thread=self._name, purpose=purpose))
            if self._question is not None:
                inputs.put_nowait(self._question.event)
            self._ready.set()
            while True:
                event = await inputs.get()
                if isinstance(event, ConversationEnded):
                    if event.error:
                        raise AgentError(event.error)
                    return
                if read is None:
                    continue
                if isinstance(event, ConversationQuestion) and (
                    self._question is None or self._question.event is not event
                ):
                    continue
                text = await read(event)
                while not text.strip():
                    text = await read(event)
                question_id = event.question_id if isinstance(event, ConversationQuestion) else None
                await self.send(text, question_id=question_id)
        finally:
            self._flow_inputs = None
            await self.end()

    async def send(self, text: str, *, question_id: str | None = None) -> None:
        """Answer the question shown when writing began, or queue an ordinary message."""
        if self._ending or not text.strip():
            return
        if text.strip() == "/end":
            await self.end()
            return
        pending = self._question
        if (
            pending is not None
            and pending.event.question_id == question_id
            and self._interruption is None
        ):
            question = pending.event.question
            if (
                isinstance(question, Ask | Select)
                and WRITE_CONFIRMATION not in question.tags
                and text.strip() in question.options
            ):
                answer = Answer(values=(text.strip(),))
            else:
                answer = Answer(values=(text,), other=not isinstance(question, Chat))
            await self._resolve_question(pending, answer)
            return
        message = ConversationMessage(thread=self._name, text=text)
        self._waiting.append(message)
        self._ready.set()
        await self._reporter.report(message)

    async def ask(self, question: Question) -> Answer:
        """Publish a tool question and wait for input sent after it appears."""
        if not isinstance(question, Ask | Select | Chat | Form):
            raise FlowError("This kind of question is not supported in a conversation.")
        if not self._replying or self._ending or self._interruption is not None:
            return self._withdrawn_answer(question)
        if self._question is not None:
            raise FlowError("This thread already has a question. Ask again after it is answered.")
        event = ConversationQuestion(thread=self._name, question_id=uuid4().hex, question=question)
        pending = _PendingQuestion(event, asyncio.get_running_loop().create_future())
        self._question = pending
        try:
            self._turn_questions.append(event)
            await self._reporter.report(event)
            if self._flow_inputs is not None:
                self._flow_inputs.put_nowait(event)
            answer = await pending.answer
        finally:
            if self._question is pending:
                await self._resolve_question(pending, None)
        if answer is None:
            return self._withdrawn_answer(question)
        return answer

    @staticmethod
    def _withdrawn_answer(question: Question) -> Answer:
        if WRITE_CONFIRMATION in question.tags:
            return Answer()
        raise FlowError("The question was withdrawn unanswered.")

    async def answer_question(self, question_id: str, answer: Answer) -> bool:
        """Submit a choice or form answer for the displayed question."""
        pending = self._question
        if (
            pending is None
            or pending.event.question_id != question_id
            or self._ending
            or self._interruption is not None
            or not self._valid_answer(pending.event.question, answer)
        ):
            return False
        await self._resolve_question(pending, answer)
        return True

    @classmethod
    def _valid_answer(cls, question: Ask | Select | Chat | Form, answer: Answer) -> bool:
        if isinstance(question, Form):
            return (
                not answer.values
                and len(question.fields) == len(answer.answers)
                and all(
                    cls._valid_answer(field, each)
                    for field, each in zip(question.fields, answer.answers, strict=True)
                )
            )
        if answer.answers:
            return False
        if isinstance(question, Chat):
            return len(answer.values) == 1 and bool(answer.value.strip())
        if isinstance(question, Ask) and len(answer.values) != 1:
            return False
        choices = answer.values
        if answer.other:
            if not choices or not choices[-1].strip():
                return False
            choices = choices[:-1]
        return all(choice in question.options for choice in choices)

    async def _resolve_question(self, pending: _PendingQuestion, answer: Answer | None) -> None:
        self._question = None
        event = ConversationAnswer(
            thread=self._name, question_id=pending.event.question_id, answer=answer
        )
        self._turn_questions.append(event)
        try:
            await self._reporter.report(event)
        finally:
            if not pending.answer.done():
                pending.answer.set_result(answer)

    async def _withdraw_question(self) -> None:
        if self._question is not None:
            await self._resolve_question(self._question, None)

    async def interrupt(self) -> None:
        """Request an interrupt once for the current reply, if there is one."""
        if self._replying and self._interruption is None:
            self._interruption = asyncio.create_task(self._interrupt())
            await asyncio.shield(self._interruption)

    async def end(self) -> None:
        """End the thread, keeping any interrupted reply and discarding waiting messages."""
        self._ending = True
        self._waiting.clear()
        self._ready.set()
        await self.interrupt()
        await asyncio.shield(self._worker)

    async def _run(self) -> None:
        error = ""
        messages: list[ConversationMessage | str] = []
        try:
            while not self._ending:
                if not messages:
                    await self._ready.wait()
                    if self._ending:
                        break
                    messages = [self._waiting.pop(0)]
                reply = await self._turn(messages)
                messages, self._waiting = self._waiting, []
                self._ready.clear()
                if not messages and not self._ending and self._flow_inputs is not None:
                    self._flow_inputs.put_nowait(reply)
        except Exception as failure:
            error = str(failure)
        finally:
            self._ending = True
            self._waiting.clear()
            try:
                await self._session.close()
            except Exception as failure:
                error = error or str(failure)
            ended = ConversationEnded(thread=self._name, error=error)
            try:
                await self._reporter.report(ended)
            finally:
                if self._flow_inputs is not None:
                    self._flow_inputs.put_nowait(ended)

    async def _turn(self, queued: list[ConversationMessage | str]) -> ConversationReply:
        count = sum(isinstance(item, ConversationMessage) for item in queued)
        if count:
            await self._reporter.report(
                ConversationMessagesDelivered(thread=self._name, count=count)
            )
        messages = [item.text if isinstance(item, ConversationMessage) else item for item in queued]
        message = "\n\n".join(messages)
        if self._restore_history:
            history = json.dumps(self._history, ensure_ascii=False)
            message = (
                "Your last reply was interrupted by the developer. The session has been replaced. "
                "Use this conversation history as context.\n\n"
                f"{history}\n\nNew developer messages:\n{message}"
            )
            self._restore_history = False
        timed_out = False
        try:
            reply = await self._reply(message)
        except InterruptTimeout as failure:
            if self._reopen is None:
                raise
            timed_out = True
            reply = Reply(text=failure.partial, interrupted=True)
        if self._reopen is not None:
            self._history.append(
                {
                    "messages": messages,
                    "output": self._turn_output.copy(),
                    "questions": [event.model_dump(mode="json") for event in self._turn_questions],
                    "reply": reply.text,
                    "interrupted": reply.interrupted,
                }
            )
            self._turn_output.clear()
        self._turn_questions.clear()
        event = ConversationReply(thread=self._name, text=reply.text, interrupted=reply.interrupted)
        await self._reporter.report(event)
        if timed_out and not self._ending and self._reopen is not None:
            self._session = await self._reopen()
            self._restore_history = True
        return event

    async def _reply(self, message: str) -> Reply:
        self._replying = True
        try:
            return await self._session.send(message)
        finally:
            self._replying = False
            if self._interruption is not None:
                # A late interrupt belongs to this turn even if the answer just arrived.
                await self._interruption
                self._interruption = None
            await self._withdraw_question()

    async def _interrupt(self) -> None:
        withdrawal = (
            asyncio.create_task(self._withdraw_question()) if self._question is not None else None
        )
        try:
            with suppress(AgentError):  # The same failure comes back through send.
                await self._session.interrupt()
        finally:
            if withdrawal is not None:
                await withdrawal
        await self._reporter.report(ConversationInterrupt(thread=self._name))
