"""The stop between steps."""

import asyncio

from fugue.core.reporting import (
    HOLD,
    PERMISSION,
    Answer,
    Ask,
    Reporter,
    RunResumed,
    RunStopped,
    StopReason,
)
from fugue.errors import FlowStopped


class Checkpoint:
    """Asks the person running a flow before each step, except the first, whether to go on.

    One is made for each run and handed to its steps. Answering no stops the run. The run is
    then Stopped, not Finished: it waits before the step, with nothing lost, and the same
    question comes back whenever the person asks for it. They can answer no again, as often as
    they like; a yes goes on. A run started with `auto` answers the first question itself (it is
    tagged as a permission) and never stops here.

    An interface that cannot leave a question waiting (a terminal prompt) ends the run instead,
    by raising `FlowStopped`; running the command again continues from where it stopped.
    """

    def __init__(self, reporter: Reporter) -> None:
        self._reporter = reporter
        self._passed = 0
        self._held_step: str | None = None

    async def pass_(self, step: str, *, changed: asyncio.Event | None = None) -> bool:
        """Ask before starting. Return false if the pending step changes."""
        first = self._passed == 0
        self._passed += 1
        if first:
            return True
        question = Ask(text=f"Continue with \u201c{step}\u201d?", default="yes", tags=(PERMISSION,))
        if self._held_step is None:
            answer = await self._ask(question, changed)
            if answer is None:
                return False
            if answer.value == "yes":
                return True
            if not self._reporter.can_hold:
                raise FlowStopped(f"Stopped before \u201c{step}\u201d.")

        if self._held_step != step:
            self._held_step = step
            await self._reporter.report(
                RunStopped(
                    reason=StopReason.DECLINED,
                    message=f"Stopped before \u201c{step}\u201d.",
                    step=step,
                )
            )
        held = question.model_copy(update={"tags": (HOLD,)})
        while (answer := await self._ask(held, changed)) is not None:
            if answer.value == "yes":
                self._held_step = None
                await self._reporter.report(RunResumed(step=step))
                return changed is None or not changed.is_set()
        return False

    async def _ask(self, question: Ask, changed: asyncio.Event | None) -> Answer | None:
        if changed is None:
            return await self._reporter.ask(question)
        if changed.is_set():
            return None
        ask = asyncio.create_task(self._reporter.ask(question))
        change = asyncio.create_task(changed.wait())
        try:
            await asyncio.wait((ask, change), return_when=asyncio.FIRST_COMPLETED)
            return None if changed.is_set() else ask.result()
        finally:
            ask.cancel()
            change.cancel()
            await asyncio.gather(ask, change, return_exceptions=True)
