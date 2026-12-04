import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from fugue.config import ExperimentConfig
from fugue.core.agents.adapter import AgentSession
from fugue.core.agents.conversation import ConversationSave, ConversationThread
from fugue.core.agents.tools import WriteConfirmation
from fugue.core.github import Github
from fugue.core.reporting import (
    Answer,
    ConversationAnswer,
    ConversationMessage,
    ConversationQuestion,
    Event,
    SilentReporter,
)
from fugue.core.work.question.experiments import QuestionExperiments

PROPOSAL = {"what": "Compare two parsers", "why": "Choose a parser for the idea"}


class RecordingReporter(SilentReporter):
    def __init__(self) -> None:
        self.events: list[Event] = []
        self.questions: asyncio.Queue[ConversationQuestion] = asyncio.Queue()

    async def report(self, event: Event) -> None:
        self.events.append(event)
        if isinstance(event, ConversationQuestion):
            self.questions.put_nowait(event)

    async def next_question(self) -> ConversationQuestion:
        return await asyncio.wait_for(self.questions.get(), timeout=1)


@pytest.fixture
def experiment_mocks(monkeypatch: pytest.MonkeyPatch) -> tuple[MagicMock, MagicMock, AsyncMock]:
    github = MagicMock(spec=Github)
    github.artifact = MagicMock(create=AsyncMock())
    deliver = MagicMock()
    run = AsyncMock()
    monkeypatch.setattr(ExperimentConfig, "load", MagicMock(return_value=ExperimentConfig()))
    monkeypatch.setattr(QuestionExperiments, "_run", run)
    return github, deliver, run


@asynccontextmanager
async def experiment_conversation(
    tmp_path: Path, github: MagicMock, deliver: MagicMock
) -> AsyncIterator[tuple[ConversationThread, RecordingReporter, QuestionExperiments]]:
    reporter = RecordingReporter()
    experiments = QuestionExperiments(github, 297, reporter, deliver, tmp_path)
    thread = ConversationThread(
        "talk",
        AsyncMock(spec=AgentSession),
        reporter,
        save=ConversationSave(),
        before_end=experiments.confirm_end,
    )
    thread._replying = True
    try:
        yield thread, reporter, experiments
    finally:
        thread._replying = False
        await thread.end()
        await experiments.close()


def test_typed_question(
    tmp_path: Path, experiment_mocks: tuple[MagicMock, MagicMock, AsyncMock]
) -> None:
    github, deliver, run = experiment_mocks

    async def scenario() -> None:
        async with experiment_conversation(tmp_path, github, deliver) as (
            thread,
            reporter,
            experiments,
        ):
            proposal = asyncio.ensure_future(experiments.tools(thread)[0].run(PROPOSAL))
            question = await reporter.next_question()
            note = "Could we try café input first?"
            await thread.send(note, question_id=question.question_id)

            result = await proposal
            assert json.loads(result) == {"status": "note", "note": note}
            assert note in result
            assert experiments.unfinished == ()

    asyncio.run(scenario())
    run.assert_not_called()
    github.artifact.create.assert_not_called()
    deliver.assert_not_called()


def test_addition(tmp_path: Path, experiment_mocks: tuple[MagicMock, MagicMock, AsyncMock]) -> None:
    github, deliver, run = experiment_mocks

    async def scenario() -> None:
        async with experiment_conversation(tmp_path, github, deliver) as (
            thread,
            reporter,
            experiments,
        ):
            proposal = asyncio.ensure_future(experiments.tools(thread)[0].run(PROPOSAL))
            question = await reporter.next_question()
            addition = "Include empty input."
            assert await thread.answer_question(
                question.question_id, Answer(values=(addition,), other=True)
            )

            assert json.loads(await proposal) == {"status": "started", "number": 1}
            assert len(experiments.unfinished) == 1
            assert experiments.unfinished[0].status == "Queued"
            assert experiments._pending[0].description.addition == addition

    asyncio.run(scenario())
    run.assert_awaited_once()


@pytest.mark.parametrize("text", ["run", "yes"])
def test_typed_choice_does_not_start_experiment(
    text: str, tmp_path: Path, experiment_mocks: tuple[MagicMock, MagicMock, AsyncMock]
) -> None:
    github, deliver, run = experiment_mocks

    async def scenario() -> None:
        async with experiment_conversation(tmp_path, github, deliver) as (
            thread,
            reporter,
            experiments,
        ):
            proposal = asyncio.ensure_future(experiments.tools(thread)[0].run(PROPOSAL))
            question = await reporter.next_question()
            await thread.send(text, question_id=question.question_id)

            assert json.loads(await proposal) == {"status": "note", "note": text}
            assert experiments.unfinished == ()

    asyncio.run(scenario())
    run.assert_not_called()


def test_typed_choice_does_not_confirm_write() -> None:
    perform = AsyncMock()

    async def scenario() -> None:
        reporter = RecordingReporter()
        thread = ConversationThread("talk", AsyncMock(spec=AgentSession), reporter)
        thread._replying = True
        try:
            confirmation = WriteConfirmation(thread, "talk")
            write = asyncio.create_task(confirmation.run("Save?", "Preview", perform))
            question = await reporter.next_question()
            await thread.send("confirm", question_id=question.question_id)

            assert json.loads(await write) == {"status": "note", "note": "confirm"}
        finally:
            thread._replying = False
            await thread.end()

    asyncio.run(scenario())
    perform.assert_not_called()


def test_earlier_draft(
    tmp_path: Path, experiment_mocks: tuple[MagicMock, MagicMock, AsyncMock]
) -> None:
    github, deliver, run = experiment_mocks

    async def scenario() -> None:
        async with experiment_conversation(tmp_path, github, deliver) as (
            thread,
            reporter,
            experiments,
        ):
            proposal = asyncio.ensure_future(experiments.tools(thread)[0].run(PROPOSAL))
            question = await reporter.next_question()
            draft = "I was still writing this when the preview opened."
            await thread.send(draft, question_id=None)

            message = ConversationMessage(thread="talk", text=draft)
            assert reporter.events[-1] == message
            assert thread._waiting == [message]
            assert not proposal.done()
            assert experiments.unfinished == ()
            assert await thread.answer_question(question.question_id, Answer(values=("no",)))
            assert json.loads(await proposal) == {"status": "declined"}

    asyncio.run(scenario())
    run.assert_not_called()


@pytest.mark.parametrize("end", [False, True], ids=["interrupt", "end"])
def test_withdrawn(
    end: bool, tmp_path: Path, experiment_mocks: tuple[MagicMock, MagicMock, AsyncMock]
) -> None:
    github, deliver, run = experiment_mocks

    async def scenario() -> None:
        async with experiment_conversation(tmp_path, github, deliver) as (
            thread,
            reporter,
            experiments,
        ):
            proposal = asyncio.ensure_future(experiments.tools(thread)[0].run(PROPOSAL))
            question = await reporter.next_question()
            if end:
                await thread.send("/end", question_id=question.question_id)
            else:
                await thread.interrupt()

            assert (
                ConversationAnswer(thread="talk", question_id=question.question_id, answer=None)
                in reporter.events
            )
            assert json.loads(await proposal) == {"status": "declined"}
            assert experiments.unfinished == ()

    asyncio.run(scenario())
    run.assert_not_called()


def test_proposed_again(
    tmp_path: Path, experiment_mocks: tuple[MagicMock, MagicMock, AsyncMock]
) -> None:
    github, deliver, run = experiment_mocks

    async def scenario() -> None:
        async with experiment_conversation(tmp_path, github, deliver) as (
            thread,
            reporter,
            experiments,
        ):
            propose = experiments.tools(thread)[0].run
            first = asyncio.ensure_future(propose(PROPOSAL))
            question = await reporter.next_question()
            await thread.send("Try one more parser?", question_id=question.question_id)
            first_result = json.loads(await first)
            assert first_result == {"status": "note", "note": "Try one more parser?"}

            revised = asyncio.ensure_future(propose({**PROPOSAL, "what": "Compare three parsers"}))
            preview = await reporter.next_question()
            assert preview.question_id != question.question_id
            assert "Compare three parsers" in preview.question.body
            assert await thread.answer_question(preview.question_id, Answer(values=("run",)))
            assert json.loads(await revised) == {"status": "started", "number": 1}
            assert experiments.unfinished[0].number == 1
            assert experiments._pending[0].description.addition == ""

    asyncio.run(scenario())
    run.assert_awaited_once()
