"""What happens around every run: events say which run they belong to, and are recorded."""

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from fugue.core.reporting import (
    Answer,
    Answered,
    ConversationQuestion,
    ConversationReply,
    Event,
    Message,
    PartFinished,
    PartStarted,
    Question,
    Reporter,
    StepStarted,
)

if TYPE_CHECKING:
    from fugue.core.agents.work_thread import WorkAgentThread


class RunReporter(Reporter):
    """Wraps the reporter of whoever starts a flow.

    Every event is stamped with the run id and the flow, appended to the run's record when
    there is one, and then passed on. A question is passed on too, and its answer is recorded;
    with `auto`, a question tagged as a permission is answered with its default instead.
    The steps of a flow only ever see this reporter, so they never handle ids or files.
    """

    def __init__(
        self,
        inner: Reporter,
        *,
        run_id: str,
        flow: str,
        record: Path | None,
        auto: bool = False,
        observe: Callable[[Event], None] | None = None,
    ) -> None:
        self._inner = inner
        self._auto = auto
        self._run_id = run_id
        self._flow = flow
        self._record = record
        self._step = ""
        self._observe = observe
        self.work_agents: dict[str, WorkAgentThread] = {}
        self.keep_work_sessions = inner.keep_work_sessions
        self.conversation_input_is_direct = inner.conversation_input_is_direct

    @property
    def can_hold(self) -> bool:  # type: ignore[override]
        return self._inner.can_hold

    @property
    def can_converse(self) -> bool:
        return self._inner.can_converse

    async def read_conversation(self, event: ConversationQuestion | ConversationReply) -> str:
        return await self._inner.read_conversation(event)

    @property
    def record(self) -> Path | None:
        """The file this run is recorded in, if it is recorded."""
        return self._record

    async def report(self, event: Event) -> None:
        if isinstance(event, StepStarted):
            self._step = event.step
        update = {"run_id": self._run_id, "flow": self._flow}
        if isinstance(event, PartStarted | PartFinished) and not event.step:
            update["step"] = self._step  # a part belongs to the step that is running
        stamped = event.model_copy(update=update)
        if self._observe is not None:
            self._observe(stamped)
        self._write(stamped)
        await self._inner.report(stamped)

    async def ask(self, question: Question) -> Answer:
        auto = self._auto and question.is_permission
        if auto:
            answer = question.default_answer()
            await self.report(Message(text=f"{question.text} {answer.text} (automatic)"))
        else:
            agent = self.work_agents.get(question.asked_by)
            if agent is None:
                answer = await self._inner.ask(question)
            else:
                answer = await agent.ask(self._inner, question)
        self._write(
            Answered(
                run_id=self._run_id,
                flow=self._flow,
                question=question.text,
                answer=answer.text,
                other=answer.other,
                auto=auto,
            )
        )
        return answer

    def _write(self, event: Event) -> None:
        if self._record is None:
            return
        self._record.parent.mkdir(parents=True, exist_ok=True)
        with self._record.open("a", encoding="utf-8") as file:
            file.write(event.model_dump_json() + "\n")
