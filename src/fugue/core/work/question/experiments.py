"""Preview and queue experiments during a Question conversation."""

import asyncio
import json
from collections import deque
from functools import partial
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fugue.config import ExperimentConfig
from fugue.core.agents.conversation_agent import QuestionConversationAgent
from fugue.core.agents.experiment_agent import (
    ExperimentAgent,
    ExperimentDescription,
    ExperimentStatus,
)
from fugue.core.agents.tools import QuestionReporter, Tool
from fugue.core.reporting import Answer, Ask, ConversationOutput, Reporter
from fugue.core.reporting.questions import WRITE_CONFIRMATION
from fugue.core.work.question.context import QuestionContext
from fugue.errors import ConfigError


class ExperimentProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    what: str = Field(min_length=1, description="What the experiment should try.")
    why: str = Field(min_length=1, description="What the result would help the developer decide.")


class QuestionExperiments:
    """Run accepted experiments in order without blocking the conversation."""

    def __init__(self, repository: Path, reporter: Reporter) -> None:
        self._repository = repository
        self._reporter = reporter
        self._last_number = 0
        self._pending: deque[tuple[int, ExperimentDescription, ExperimentConfig]] = deque()
        self._worker: asyncio.Task[None] | None = None
        self._closed = False

    def resume_from(self, context: QuestionContext) -> None:
        self._last_number = max(
            (
                int(match[1])
                for report in context.experiment_reports
                if (match := context.EXPERIMENT_FILE.fullmatch(report.name))
            ),
            default=0,
        )

    def tools(self, reporter: QuestionReporter) -> tuple[Tool, ...]:
        return (
            Tool(
                "propose_experiment",
                "Preview a trial that could inform the Question. Fugue asks the developer "
                "whether to run it as proposed, run it with a typed addition, or decline. "
                "An accepted experiment runs in the background when its turn comes.",
                ExperimentProposal.model_json_schema(),
                partial(self._propose, reporter=reporter),
            ),
        )

    async def _propose(self, args: dict[str, Any], *, reporter: QuestionReporter) -> str:
        try:
            proposal = ExperimentProposal.model_validate(args)
            config = ExperimentConfig.load()
        except (ValidationError, ConfigError) as error:
            return json.dumps({"error": str(error)})

        answer = await reporter.ask(
            Ask(
                text="Run this experiment?",
                body=(
                    f"## What\n\n{proposal.what}\n\n## Why\n\n{proposal.why}\n\n"
                    f"## Limits\n\nUp to {config.max_turns} turns and USD "
                    f"{config.max_budget_usd:g} in spend.\n\n"
                    "Uncommitted work is excluded. The report will be attached to this "
                    "Question. Submitting an addition accepts the experiment with that addition."
                ),
                tags=(WRITE_CONFIRMATION,),
                asked_by=QuestionConversationAgent.name,
                options=("run", "no"),
                default="no",
                other="Add to the experiment and run",
            )
        )
        if self._closed:
            return json.dumps({"status": "declined"})
        match answer:
            case Answer(values=("run",), other=False, answers=()):
                addition = ""
            case Answer(values=(text,), other=True, answers=()) if text.strip().casefold() not in {
                "",
                "no",
                "run",
                "yes",
            }:
                addition = text.strip()
            case _:
                return json.dumps({"status": "declined"})

        self._last_number += 1
        description = ExperimentDescription(what=proposal.what, why=proposal.why, addition=addition)
        self._pending.append((self._last_number, description, config))
        queued = self._worker is not None and not self._worker.done()
        if not queued:
            self._worker = asyncio.create_task(self._run())
        return json.dumps(
            {"status": "queued" if queued else "started", "number": self._last_number}
        )

    async def _run(self) -> None:
        while self._pending:
            number, description, config = self._pending.popleft()
            report = await ExperimentAgent(self._repository, config).run(description)
            if report.status is ExperimentStatus.FAILED and not self._closed:
                reason = f" {report.reason}" if report.reason else ""
                await self._reporter.report(
                    ConversationOutput(
                        thread=QuestionConversationAgent.name,
                        text=f"Experiment {number} failed.{reason}",
                        notice=True,
                    )
                )

    async def close(self) -> None:
        """Discard queued work and wait for the active experiment's cleanup."""
        self._closed = True
        self._pending.clear()
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
