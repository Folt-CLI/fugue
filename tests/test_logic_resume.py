import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from fugue.core.github import Github
from fugue.core.reporting import PERMISSION, Answer, Ask, Question, SilentReporter
from fugue.core.work.logic.nodes import AnalyseNode, DecideNode
from fugue.core.work.logic.state import LogicState
from fugue.core.work.logic.versions import Analysis, Version
from fugue.models import Artifact, Ticket

CHOOSE = "Choose among them"
AGAIN = "Analyse again"


class RecordingReporter(SilentReporter):
    def __init__(self, answer: str = CHOOSE) -> None:
        self.answer = answer
        self.questions: list[Question] = []

    async def ask(self, question: Question) -> Answer:
        self.questions.append(question)
        return Answer(values=(self.answer,))


def logic(number: int, name: str) -> tuple[str, str]:
    return f"logic_{number}.md", f"# Logic {number}: {name}\n\n## Flow\n\nSteps.\n"


def recommending(name: str) -> str:
    return f"### Recommendation\n\nTake [`{name}`](https://example.test/a).\n"


def run(
    files: list[tuple[str, str]],
    *,
    analysis: str = "_Pending._",
    solution: str = "_Not selected yet._",
    answer: str = CHOOSE,
) -> tuple[str, LogicState, MagicMock, RecordingReporter]:
    attached = [
        Artifact(number=number, id=number, type="generic", name=name, body=body, url=f"u/{number}")
        for number, (name, body) in enumerate(files, 41)
    ]
    by_number = {item.number: item for item in attached}
    ticket = Ticket(
        number=7,
        title="Ticket 7",
        issue_type="Feature",
        state="open",
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
        url="https://github.com/Folt-CLI/fugue/issues/7",
        body=f"## Analysis\n\n{analysis}\n\n## Solution\n\n{solution}\n",
    )
    github = MagicMock(spec=Github)
    github.artifact = MagicMock()
    github.artifact.list = AsyncMock(
        return_value=[item.model_copy(update={"body": ""}) for item in attached]
    )
    github.artifact.get = AsyncMock(side_effect=lambda _, number: by_number[number])
    github.artifact.create = AsyncMock(
        side_effect=lambda _, name, body: Artifact(
            number=99, id=99, type="generic", name=name, body=body, url="u/99"
        )
    )
    github.issue = MagicMock()
    github.issue.get = AsyncMock(return_value=ticket)
    github.issue.edit = AsyncMock()

    agents = MagicMock()
    agents.analyse = AsyncMock(
        return_value=Analysis(
            section="New comparison.",
            versions=(Version(number=3, name="New", text="# Logic 3: New\n"),),
        )
    )
    state = LogicState(number=7, ticket=ticket, agents=agents)
    reporter = RecordingReporter(answer)
    deps = MagicMock(github=github, reporter=reporter)
    note = asyncio.run(AnalyseNode().act(state, deps))
    github.agents = agents
    return note, state, github, reporter


def test_choose_offers_attached() -> None:
    files = [logic(1, "First"), logic(2, "Second")]

    note, state, github, reporter = run(files, analysis=recommending("logic_2.md"))

    assert note == "logic_1.md, logic_2.md"
    assert [(v.file, v.name, v.text) for v in state.versions] == [
        ("logic_1.md", "First", files[0][1]),
        ("logic_2.md", "Second", files[1][1]),
    ]
    assert state.recommended == 2
    [question] = reporter.questions
    assert isinstance(question, Ask)
    assert question.text == "Choose among the attached versions, or analyse again?"
    assert question.options == (CHOOSE, AGAIN)
    assert question.body == "- `logic_1.md`: First\n- `logic_2.md`: Second (recommended)"
    github.agents.analyse.assert_not_awaited()
    github.artifact.create.assert_not_awaited()
    github.issue.edit.assert_not_awaited()


def test_analyse_again_writes_new_versions() -> None:
    _, state, github, _ = run(
        [logic(1, "First"), logic(2, "Second")],
        analysis=recommending("logic_2.md"),
        answer=AGAIN,
    )

    assert github.agents.analyse.await_args.kwargs["first"] == 3
    assert [v.file for v in state.versions] == ["logic_3.md"]
    assert state.recommended is None


@pytest.mark.parametrize("files", [[], [("plan.md", "A plan."), ("logic_notes.md", "Notes.")]])
def test_no_files_runs_the_analysis_unasked(files: list[tuple[str, str]]) -> None:
    _, _, github, reporter = run(files)

    assert reporter.questions == []
    github.agents.analyse.assert_awaited_once()


def test_accepted_solution_runs_the_analysis_unasked() -> None:
    _, _, github, reporter = run(
        [logic(1, "First")],
        solution="**Selected:** `logic_1.md` by the developer on 2026-12-01: First.",
    )

    assert reporter.questions == []
    github.agents.analyse.assert_awaited_once()


@pytest.mark.parametrize("analysis", ["_Pending._", recommending("logic_9.md")])
def test_missing_recommendation_preselects_the_first(analysis: str) -> None:
    _, state, _, _ = run([logic(1, "First"), logic(2, "Second")], analysis=analysis)

    labels = {DecideNode._label(state, version): version for version in state.versions}
    assert len(labels) == 2
    assert DecideNode._default(state, labels) == next(iter(labels))


def test_files_are_offered_in_numeric_order() -> None:
    _, state, _, _ = run([logic(10, "Ten"), logic(2, "Two"), logic(1, "One")])

    assert [v.number for v in state.versions] == [1, 2, 10]


def test_question_is_a_decision() -> None:
    _, _, _, reporter = run([logic(1, "First")])

    [question] = reporter.questions
    assert isinstance(question, Ask)
    assert PERMISSION not in question.tags
    assert question.default == CHOOSE


def test_no_heading_uses_the_file_name() -> None:
    _, state, _, _ = run([("logic_1.md", "## Logic 1: Not the title\n\nEdited by hand.\n")])

    assert [v.name for v in state.versions] == ["logic_1.md"]
