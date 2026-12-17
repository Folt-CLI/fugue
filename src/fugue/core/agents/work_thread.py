"""A conversation thread attached to a work agent's job."""

import asyncio
from contextlib import suppress
from enum import StrEnum

from fugue.core.agents.adapter import AgentSession, InterruptTimeout, Reply
from fugue.core.agents.job import Job
from fugue.core.reporting import (
    AgentHoldChanged,
    Answer,
    ConversationEnded,
    ConversationInterrupt,
    ConversationMessage,
    ConversationMessagesDelivered,
    ConversationOutput,
    ConversationReply,
    Output,
    Question,
    Reporter,
    ToolAction,
    UsageReported,
)
from fugue.errors import AgentError, FlowError, FlowStopped


class WorkAgentState(StrEnum):
    WORKING = "working"
    HELD = "held"
    FINISHED = "finished"
    FAILED = "failed"


class _WorkingTime:
    """A turn's time limit, carried across a hold."""

    def __init__(self, seconds: float | None) -> None:
        self.remaining = seconds
        self.timer = asyncio.timeout(None)

    def resume(self) -> None:
        if self.remaining is not None and self.timer.when() is None and not self.timer.expired():
            self.timer.reschedule(asyncio.get_running_loop().time() + self.remaining)

    def pause(self) -> None:
        if (deadline := self.timer.when()) is not None and not self.timer.expired():
            self.remaining = max(0.0, deadline - asyncio.get_running_loop().time())
            self.timer.reschedule(None)


class WorkAgentThread:
    """Queue messages for the job runner, then own the session for read-only follow-up."""

    _CONTINUE = (
        "Carry on with the job, taking the developer's messages into account. "
        "Send the whole answer in the requested format."
    )

    def __init__(self, job: Job, reporter: Reporter) -> None:
        self._job = job
        self._reporter = reporter
        self._waiting: list[str] = []
        self._ready = asyncio.Event()
        self._connected = False
        self._state = WorkAgentState.WORKING
        self._closing = False
        self._resuming = False
        self._replying: tuple[AgentSession, asyncio.Event] | None = None
        self._interruption: asyncio.Task[None] | None = None
        self._clock: _WorkingTime | None = None
        self._questions: set[asyncio.Task[Answer]] = set()
        self._finished_worker: asyncio.Task[None] | None = None
        self.job_task: asyncio.Task[str] | None = None

    @property
    def state(self) -> WorkAgentState:
        return self._state

    @property
    def held(self) -> bool:
        return self._state is WorkAgentState.HELD

    @property
    def ended(self) -> bool:
        """Whether the job has ended, even if its thread can still take messages."""
        return self._state in (WorkAgentState.FINISHED, WorkAgentState.FAILED)

    @property
    def read_only(self) -> bool:
        return self._state is WorkAgentState.FINISHED

    @property
    def accepting_messages(self) -> bool:
        return self._connected and not self._closing

    def connect(self) -> bool:
        """Open the thread for input while its session is available."""
        if self._closing or (self.ended and not self.read_only):
            return False
        self._connected = True
        return True

    async def send(self, text: str) -> None:
        """Accept a message for delivery after the current turn."""
        if not self.accepting_messages or not text.strip():
            return
        if text.strip() == "/resume":
            await self.resume()
            return
        self._waiting.append(text)
        self._ready.set()
        await self._reporter.report(ConversationMessage(thread=self._job.name, text=text))

    async def resume(self) -> None:
        """Hand back a held step after all messages in the thread have been answered."""
        if self.held and not self._closing:
            self._resuming = True
            self._ready.set()

    async def interrupt(self) -> None:
        """Interrupt the current reply and wait for the thread to settle that turn."""
        if not self._connected or self._replying is None or self._interruption is not None:
            return
        session, settled = self._replying
        self._interruption = asyncio.create_task(self._interrupt(session))
        self._update_clock()
        await settled.wait()

    async def _interrupt(self, session: AgentSession) -> None:
        request = asyncio.create_task(session.interrupt())
        self._withdraw_questions()
        with suppress(AgentError):  # The session also raises the failure from send.
            await request
        await self._reporter.report(ConversationInterrupt(thread=self._job.name))

    async def stop_held(self) -> None:
        """Stop the held step and let the runner close its session."""
        if self.held:
            self._closing = True
            self._ready.set()
            await self.interrupt()

    def keep_finished(self, session: AgentSession) -> bool:
        """Take ownership of a successful session for the rest of the screen's lifetime."""
        if self._closing:
            return False
        session.make_read_only()
        self._state = WorkAgentState.FINISHED
        self._finished_worker = asyncio.create_task(self._talk_when_finished(session))
        return True

    async def close(self) -> None:
        """Close a kept session or stop a held job when the screen closes."""
        if self._finished_worker is None:
            await self.stop_held()
            self._closing = True
            if self.job_task is not None:
                await asyncio.gather(self.job_task, return_exceptions=True)
            return
        self._closing = True
        self._ready.set()
        try:
            await self.interrupt()
        finally:
            await asyncio.shield(self._finished_worker)

    async def _talk_when_finished(self, session: AgentSession) -> None:
        error = ""
        try:
            while not self._closing:
                if not self._waiting:
                    self._ready.clear()
                    await self._ready.wait()
                    continue
                messages = await self._take_waiting()
                await self._reply(session, "\n\n".join(messages))
        except Exception as failure:
            error = str(failure)
            self._state = WorkAgentState.FAILED
        finally:
            self._closing = True
            self._waiting.clear()
            try:
                await session.close()
            except Exception as failure:
                error = error or str(failure)
            await self.report_ended(error)

    async def ask(self, reporter: Reporter, question: Question) -> Answer:
        """Use the run's usual question while pausing the work agent's time limit."""
        if self.read_only:
            raise FlowError("This work agent has finished and cannot ask run questions.")
        if self._replying is None or self._interruption is not None or self._closing:
            raise FlowError("The question was withdrawn unanswered.")
        task = asyncio.create_task(reporter.ask(question))
        self._questions.add(task)
        self._update_clock()
        try:
            return await task
        except asyncio.CancelledError:
            if task not in self._questions:
                raise FlowError("The question was withdrawn unanswered.") from None
            raise
        finally:
            self._questions.discard(task)
            self._update_clock()

    def _withdraw_questions(self) -> None:
        for task in tuple(self._questions):
            if task.cancel():
                self._questions.remove(task)

    def _update_clock(self) -> None:
        if self._clock is not None:
            if self._questions or self._interruption is not None:
                self._clock.pause()
            else:
                self._clock.resume()

    async def show(
        self,
        text: str,
        tool: ToolAction | None = None,
        *,
        on_page: bool = True,
        in_thread: bool = True,
    ) -> None:
        """Report the adapter's visible output to the AI page and the connected thread."""
        if on_page:
            await self._reporter.report(Output(stream="ai", text=text, agent=self._job.name))
        if in_thread and self._connected:
            await self._reporter.report(
                ConversationOutput(thread=self._job.name, text=text, tool=tool)
            )

    async def answer(self, session: AgentSession, prompt: str) -> str:
        """Get a full answer after every queued message has received a reply."""
        messages: list[str] = []
        remaining = self._job.timeout
        while True:
            clock = _WorkingTime(remaining)
            reply = await self._reply(session, prompt, clock)
            if reply.interrupted:
                self._waiting[:0] = messages
                await self._talk_while_held(session, delivered=len(messages))
                messages = []
                prompt = self._CONTINUE
                remaining = clock.remaining
                continue
            if not messages and not self._waiting:
                return reply.text
            messages = await self._take_waiting()
            prompt = self._message_prompt(messages) if messages else self._CONTINUE
            remaining = self._job.timeout

    async def _talk_while_held(self, session: AgentSession, *, delivered: int) -> None:
        while not self._closing:
            if self._waiting:
                messages = await self._take_waiting(delivered=delivered)
                reply = await self._reply(session, self._message_prompt(messages))
                if reply.interrupted:
                    self._waiting[:0] = messages
                    delivered = len(messages)
                else:
                    delivered = 0
            elif self._resuming:
                self._resuming = False
                await self._set_held(False)
                return
            else:
                self._ready.clear()
                await self._ready.wait()
        raise FlowStopped(f"Stopped while the {self._job.name} agent was held.")

    async def _take_waiting(self, *, delivered: int = 0) -> list[str]:
        messages, self._waiting = self._waiting, []
        # A batch retried after an interrupt was already marked as delivered.
        if (count := len(messages) - delivered) > 0:
            await self._reporter.report(
                ConversationMessagesDelivered(thread=self._job.name, count=count)
            )
        return messages

    def _message_prompt(self, messages: list[str]) -> str:
        timing = "the step was held" if self.held else "you were working"
        return (
            f"The developer sent these messages while {timing}. Reply to them now. "
            "The full answer for the job will be requested separately.\n\n" + "\n\n".join(messages)
        )

    async def _reply(
        self, session: AgentSession, message: str, clock: _WorkingTime | None = None
    ) -> Reply:
        settled = asyncio.Event()
        self._replying = session, settled
        try:
            try:
                reply = await self._send(session, message, clock)
            finally:
                self._replying = None
                interruption = self._interruption
                if interruption is not None:
                    try:
                        await asyncio.shield(interruption)
                    finally:
                        self._interruption = None
                self._withdraw_questions()
            await self._report_reply(reply)
            if reply.interrupted and interruption is None:
                raise AgentError(f"the {self._job.name} agent's reply was interrupted")
            if reply.interrupted and self._state is WorkAgentState.WORKING:
                await self._set_held(True)
            return reply
        except InterruptTimeout as failure:
            await self._report_reply(Reply(text=failure.partial, interrupted=True))
            raise
        finally:
            settled.set()

    async def _send(self, session: AgentSession, message: str, clock: _WorkingTime | None) -> Reply:
        if clock is None:
            return await session.send(message)
        try:
            async with clock.timer:
                self._clock = clock
                self._update_clock()
                try:
                    return await session.send(message)
                finally:
                    clock.pause()
                    self._clock = None
        except TimeoutError:
            if self._job.timeout is None:
                raise
            raise AgentError(
                f"the {self._job.name} agent did not answer in {self._job.timeout:.0f} seconds"
            ) from None

    async def _report_reply(self, reply: Reply) -> None:
        if reply.tokens_in > 0 or reply.tokens_out > 0:
            await self._reporter.report(
                UsageReported(
                    agent=self._job.name,
                    tokens_in=reply.tokens_in,
                    tokens_out=reply.tokens_out,
                )
            )
        if self._connected:
            await self._reporter.report(
                ConversationReply(
                    thread=self._job.name, text=reply.text, interrupted=reply.interrupted
                )
            )

    async def _set_held(self, held: bool) -> None:
        self._state = WorkAgentState.HELD if held else WorkAgentState.WORKING
        await self._reporter.report(AgentHoldChanged(agent=self._job.name, held=held))

    def stop(self, *, failed: bool) -> None:
        """Stop accepting messages before the runner closes the session."""
        self._state = WorkAgentState.FAILED if failed else WorkAgentState.FINISHED
        self._closing = True
        self._waiting.clear()
        self._withdraw_questions()

    async def report_ended(self, error: str) -> None:
        if self._connected:
            await self._reporter.report(ConversationEnded(thread=self._job.name, error=error))
