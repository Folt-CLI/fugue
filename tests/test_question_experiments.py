import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from unittest.mock import AsyncMock, MagicMock

import pygit2
import pytest

from fugue.config import ExperimentConfig
from fugue.core.agents.adapter import AgentSession
from fugue.core.agents.conversation import ConversationSave, ConversationThread
from fugue.core.agents.experiment_sandbox import ExperimentSandbox
from fugue.core.agents.experiment_secrets import holds_secrets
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
from fugue.core.work.question.experiments import ExperimentFolders, QuestionExperiments
from fugue.errors import AgentError, FlowError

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
def experiment_mocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[MagicMock, MagicMock, AsyncMock]:
    github = MagicMock(spec=Github)
    github.artifact = MagicMock(create=AsyncMock())
    github.repository = MagicMock(root=tmp_path)
    deliver = MagicMock()
    run = AsyncMock()
    monkeypatch.setattr(ExperimentConfig, "load", MagicMock(return_value=ExperimentConfig()))
    monkeypatch.setattr(ExperimentSandbox, "left_out", MagicMock(return_value=()))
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


def test_secret_files_left_out(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    repo = pygit2.init_repository(str(root))
    author = pygit2.Signature("Developer", "developer@example.com")
    included = {
        ".env.example": b"KEY=\n",
        "crlf/.env.example": b"# note\r\nKEY=\r\nEMPTY=''\r\n",
        "comment/.env.example": b"# note\rKEY=value\n",
        "app/.env-dist": b"\xef\xbb\xbf# Environment\nexport KEY = \"\" # optional\nEMPTY=''\n",
        "app/secrets.py": b"KEY = 'value'\n",
        "id_ed25519.pub": b"public key\n",
    }
    excluded = {
        "unicode/.env.example": "KEY=\u2028value\n".encode(),
        "carriage-return/.env.example": b"KEY=\rvalue\n",
        ".env": b"KEY=abc\n",
        "app/.ENV": b"KEY=abc\n",
        ".env.sample": b"KEY=abc\n",
        ".envrc.template": b"KEY=placeholder\n",
        "app/.env.sample": b"\xff",
        "app/config.env": b"KEY=abc\n",
        "id_ed25519": b"key\n",
        "app/.docker/config.json": b"{}",
        ".kube/config": b"credentials\n",
        ".npmrc": b"credentials\n",
        "secrets.yaml": b"credentials\n",
        "CLIENT_SECRET_dev.JSON": b"{}",
        "service-account-prod.json": b"{}",
    }
    for name, data in {**included, **excluded}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    links = {
        "app/.env.example": ".env",
        "app/.env.template": "KEY=",
        "app/id_rsa": "../id_ed25519",
    }
    for name, target in links.items():
        (root / name).symlink_to(target)
    index = repo.index
    index.add_all()
    index.write()
    head = repo.create_commit("HEAD", author, author, "Initial files", index.write_tree(), [])

    directory = tmp_path / "first"
    directory.mkdir()
    ExperimentSandbox(directory, b"")._prepare(root)
    copy = directory / "workspace" / "repo"
    for name, data in included.items():
        assert (copy / name).read_bytes() == data
    for name in excluded.keys() | links.keys():
        assert not (copy / name).exists()
        assert not (copy / name).is_symlink()
    assert ExperimentSandbox.left_out(root) == tuple(sorted(excluded.keys() | links.keys()))

    (root / "new.pem").write_bytes(b"key\n")
    index.add("new.pem")
    index.write()
    repo.create_commit("HEAD", author, author, "Add a key", index.write_tree(), [head])

    directory = tmp_path / "second"
    directory.mkdir()
    ExperimentSandbox(directory, b"")._prepare(root)
    assert (directory / "workspace" / "repo" / ".env.example").is_file()
    assert not (directory / "workspace" / "repo" / "new.pem").exists()


def test_contents_read_only_for_examples() -> None:
    read = MagicMock(return_value=b"KEY=\n")

    assert not holds_secrets(PurePosixPath("README.md"), read)
    assert holds_secrets(PurePosixPath(".env"), read)
    assert holds_secrets(PurePosixPath("id_rsa"), read)
    read.assert_not_called()

    assert not holds_secrets(PurePosixPath(".env.example"), read)
    read.assert_called_once_with()


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        ((".env",), "    .env"),
        (
            (".env", "app/.ENV", "app\n## surprise/.env"),
            "    .env\n    app/.ENV\n    'app\\n## surprise/.env'",
        ),
        ((), "None found in the last commit."),
    ],
)
def test_preview_names_left_out_files(
    tmp_path: Path,
    experiment_mocks: tuple[MagicMock, MagicMock, AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
    names: tuple[str, ...],
    expected: str,
) -> None:
    github, deliver, run = experiment_mocks
    monkeypatch.setattr(ExperimentSandbox, "left_out", MagicMock(return_value=names))

    async def scenario() -> None:
        async with experiment_conversation(tmp_path, github, deliver) as (
            thread,
            reporter,
            experiments,
        ):
            proposal = asyncio.ensure_future(experiments.tools(thread)[0].run(PROPOSAL))
            preview = await reporter.next_question()
            assert await thread.answer_question(preview.question_id, Answer(values=("no",)))
            assert json.loads(await proposal) == {"status": "declined"}
            body = preview.question.body
            assert (
                "Up to 30 turns. Spend is checked after each model call: the experiment stops "
                "after about USD 2, and the last call can cross that amount."
            ) in body
            assert "in spend" not in body
            assert (
                "## Files left out\n\n"
                "Committed environment files, private keys and credential files are not copied. "
                f"Example environment files without values are copied.\n\n{expected}\n\n"
            ) in body

    asyncio.run(scenario())
    run.assert_not_called()


@pytest.mark.parametrize("error_type", [AgentError, pygit2.GitError])
def test_preview_fails_without_head(
    tmp_path: Path,
    experiment_mocks: tuple[MagicMock, MagicMock, AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[Exception],
) -> None:
    github, deliver, run = experiment_mocks
    message = "Cannot copy the experiment files because the repository has no commit."
    monkeypatch.setattr(ExperimentSandbox, "left_out", MagicMock(side_effect=error_type(message)))

    async def scenario() -> None:
        async with experiment_conversation(tmp_path, github, deliver) as (
            thread,
            reporter,
            experiments,
        ):
            result = await asyncio.wait_for(experiments.tools(thread)[0].run(PROPOSAL), timeout=1)
            assert json.loads(result) == {"error": message}
            assert reporter.questions.empty()

    asyncio.run(scenario())
    run.assert_not_called()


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


def test_only_marked_experiment_folders_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("fugue.core.work.question.experiments.gettempdir", lambda: str(tmp_path))
    folders = ExperimentFolders(tmp_path / "lock")
    with folders.open() as directory:
        marker = (directory / ExperimentFolders.MARKER).read_text()
    assert not directory.exists()

    directory.mkdir(mode=0o700)
    (directory / ExperimentFolders.MARKER).write_text(marker)
    (directory / "leftover").write_text("old")
    with folders.open():
        assert not (directory / "leftover").exists()

    elsewhere = tmp_path / "marker"
    elsewhere.write_text(marker)
    directory.mkdir(mode=0o700)
    (directory / "kept").write_text("mine")
    for linked in (False, True):
        if linked:
            (directory / ExperimentFolders.MARKER).symlink_to(elsewhere)
        with pytest.raises(FlowError, match="ownership marker"), folders.open():
            pass
        assert (directory / "kept").read_text() == "mine"
