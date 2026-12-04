"""Run accepted experiments and deliver their reports during a Question conversation."""

import asyncio
import json
import os
import shutil
import stat
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from pathlib import Path
from tempfile import gettempdir
from typing import Any, Literal

import pygit2
from githubkit.exception import RequestError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fugue.config import ExperimentConfig
from fugue.core.agents.conversation_agent import QuestionConversationAgent
from fugue.core.agents.experiment_agent import (
    ExperimentAgent,
    ExperimentDescription,
    ExperimentReport,
    ExperimentStatus,
)
from fugue.core.agents.experiment_sandbox import ExperimentSandbox
from fugue.core.agents.tools import QuestionReporter, Tool
from fugue.core.github import Github
from fugue.core.reporting import Answer, Ask, ConversationOutput, Reporter
from fugue.core.reporting.questions import WRITE_CONFIRMATION
from fugue.core.work.question.context import QuestionContext
from fugue.errors import AgentError, ConfigError, FlowError, GitHubError


class ExperimentProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    what: str = Field(min_length=1, description="What the experiment should try.")
    why: str = Field(min_length=1, description="What the result would help the developer decide.")


class UnfinishedExperiment(BaseModel):
    number: int
    what: str
    status: Literal["Running", "Queued", "Cancelling"]


class ExperimentFolders:
    """Own the Question's temporary folders while its ticket lock is held.

    The folder holds a marker naming its Question, and only a folder with that marker is deleted.
    An experiment can write only in a workspace further down, so it cannot change the marker.
    """

    MARKER = ".fugue-owner"

    def __init__(self, ticket_lock: Path) -> None:
        key = sha256(os.fsencode(ticket_lock.resolve())).hexdigest()[:20]
        self._key = key
        self._directory = Path(gettempdir()) / f"fugue-exp-{key}"

    @contextmanager
    def open(self) -> Iterator[Path]:
        self._remove()
        try:
            self._directory.mkdir(mode=0o700)
            (self._directory / self.MARKER).write_text(self._key, encoding="ascii")
        except OSError as error:
            raise FlowError(f"Cannot prepare experiment folders: {error}") from error
        try:
            yield self._directory
        finally:
            self._remove()

    def _remove(self) -> None:
        try:
            try:
                info = self._directory.lstat()
            except FileNotFoundError:
                return
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise FlowError(f"Experiment folder is not a private directory: {self._directory}")
            if not self._marked():
                raise FlowError(
                    f"Experiment folder has no ownership marker, so it is left in place: "
                    f"{self._directory}. Move or remove it to continue."
                )
            try:
                shutil.rmtree(self._directory)
            except PermissionError:
                # An interrupted experiment may have left directories without write access.
                for root, directories, _ in os.walk(self._directory):
                    for name in directories:
                        path = Path(root) / name
                        if not path.is_symlink():
                            path.chmod(0o700)
                shutil.rmtree(self._directory)
        except OSError as error:
            raise FlowError(f"Cannot remove experiment folders: {error}") from error

    def _marked(self) -> bool:
        try:
            fd = os.open(self._directory / self.MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return False
        with os.fdopen(fd, "rb") as marker:
            if not stat.S_ISREG(os.fstat(marker.fileno()).st_mode):
                return False
            return marker.read(len(self._key) + 1) == self._key.encode("ascii")


@dataclass
class _AcceptedExperiment:
    number: int
    description: ExperimentDescription
    config: ExperimentConfig
    cancelled: bool = False


class QuestionExperiments:
    """Run accepted experiments in order without blocking the conversation."""

    def __init__(
        self,
        github: Github,
        number: int,
        reporter: Reporter,
        deliver: Callable[[str, str], None],
        directory: Path,
    ) -> None:
        self._github = github
        self._question = number
        self._reporter = reporter
        self._deliver = deliver
        self._directory = directory
        self._last_number = 0
        self._pending: deque[_AcceptedExperiment] = deque()
        self._worker: asyncio.Task[None] | None = None
        self._active: tuple[_AcceptedExperiment, asyncio.Task[ExperimentReport]] | None = None
        self._closed = False
        self._discard_active_report = False

    @property
    def unfinished(self) -> tuple[UnfinishedExperiment, ...]:
        experiments = []
        if self._active is not None:
            entry, task = self._active
            if not task.done():
                experiments.append(
                    UnfinishedExperiment(
                        number=entry.number,
                        what=entry.description.what,
                        status="Cancelling" if entry.cancelled else "Running",
                    )
                )
        experiments.extend(
            UnfinishedExperiment(number=entry.number, what=entry.description.what, status="Queued")
            for entry in self._pending
            if not entry.cancelled
        )
        return tuple(experiments)

    def cancel(self, number: int) -> bool:
        """Cancel a specific experiment, if it can still be stopped."""
        if self._active is not None:
            entry, task = self._active
            if entry.number == number and not entry.cancelled:
                entry.cancelled = task.cancel()
                return entry.cancelled
        for entry in self._pending:
            if entry.number == number and not entry.cancelled:
                entry.cancelled = True
                return True
        return False

    async def confirm_end(self, ask: Callable[[Ask], Awaitable[Answer | None]]) -> bool:
        """Check with the developer before cancelling work to end the conversation."""
        if self.unfinished:
            answer = await ask(
                Ask(
                    text="Cancel unfinished experiments and end the conversation?",
                    options=("Cancel experiments and end", "Keep talking"),
                    default="Keep talking",
                )
            )
            if answer != Answer(values=("Cancel experiments and end",)):
                return False
            for experiment in self.unfinished:
                self.cancel(experiment.number)
        if self._worker is not None:
            await asyncio.shield(self._worker)
        return True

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
                "whether to run it as proposed, run it with an addition from the preview, "
                "or decline. A typed conversation message comes back as a note and starts "
                "nothing. Discuss the note and propose again if the experiment is still wanted. "
                "An accepted experiment runs in the background when its turn comes.",
                ExperimentProposal.model_json_schema(),
                partial(self._propose, reporter=reporter),
            ),
        )

    async def _propose(self, args: dict[str, Any], *, reporter: QuestionReporter) -> str:
        try:
            proposal = ExperimentProposal.model_validate(args)
            config = ExperimentConfig.load()
            left_out = ExperimentSandbox.left_out(self._github.repository.root)
        except (ValidationError, ConfigError, AgentError, pygit2.GitError) as error:
            return json.dumps({"error": str(error)})

        files = "\n".join(f"    {name if name.isprintable() else repr(name)}" for name in left_out)
        answer = await reporter.ask(
            Ask(
                text="Run this experiment?",
                body=(
                    f"## What\n\n{proposal.what}\n\n## Why\n\n{proposal.why}\n\n"
                    f"## Limits\n\nUp to {config.max_turns} turns. Spend is checked after each "
                    f"model call: the experiment stops after about USD {config.max_budget_usd:g}, "
                    "and the last call can cross that amount.\n\n"
                    "## Files left out\n\n"
                    "Committed environment files, private keys and credential files "
                    "are not copied. Example environment files without values are copied.\n\n"
                    f"{files or 'None found in the last commit.'}\n\n"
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
            case Answer(typed_message=True):
                return json.dumps({"status": "note", "note": answer.value}, ensure_ascii=False)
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
        self._pending.append(_AcceptedExperiment(self._last_number, description, config))
        queued = self._worker is not None and not self._worker.done()
        if not queued:
            self._worker = asyncio.create_task(self._run())
        return json.dumps(
            {"status": "queued" if queued else "started", "number": self._last_number}
        )

    async def _run(self) -> None:
        while self._pending:
            entry = self._pending.popleft()
            report = ExperimentReport(
                status=ExperimentStatus.CANCELLED, learned="No findings were recorded."
            )
            if not entry.cancelled:
                agent = ExperimentAgent(
                    self._github.repository.root, entry.config, directory=self._directory
                )
                task = asyncio.create_task(agent.run(entry.description))
                self._active = entry, task
                try:
                    report = await task
                except asyncio.CancelledError:
                    # A task cancelled before its first turn cannot return a report.
                    pass
                finally:
                    self._active = None
            if self._discard_active_report:
                return
            await self._publish(entry.number, entry.description, report)

    async def _publish(
        self, number: int, description: ExperimentDescription, report: ExperimentReport
    ) -> None:
        name = f"experiment_{number}.md"
        sections = [
            f"# Experiment {number}",
            f"Status: {report.status.value}",
            f"## What\n\n{description.what}",
            f"## Why\n\n{description.why}",
        ]
        if description.addition:
            sections.append(f"## Developer addition\n\n{description.addition}")
        if report.reason:
            sections.append(f"## Reason\n\n{report.reason}")
        sections.append(f"## What was learned\n\n{report.learned}")
        body = "\n\n".join(sections) + "\n"
        label = name
        try:
            attached = await self._github.artifact.create(self._question, name, body)
            if attached.url:
                label = f"{name} ({attached.url})"
        except (GitHubError, RequestError) as error:
            label = f"{name} (attachment failed)"
            await self._reporter.report(
                ConversationOutput(
                    thread=QuestionConversationAgent.name,
                    text=f"Could not attach {name} to Question #{self._question}. {error}",
                    notice=True,
                )
            )
        self._deliver(label, body)

    async def close(self) -> None:
        """Discard unfinished work and let any report already being published finish."""
        self._closed = True
        self._pending.clear()
        if self._active is not None:
            entry, task = self._active
            self._discard_active_report = not task.done()
            self.cancel(entry.number)
        if self._worker is not None:
            await asyncio.shield(self._worker)
