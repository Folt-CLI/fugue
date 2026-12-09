import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from test_continue_unit import ticket
from test_plan_promotion import RecordingReporter

from fugue.core.agents import Access, AgentRunner, Job, Prompts, Role
from fugue.core.agents.fake import FakeAdapter
from fugue.core.github import Github
from fugue.core.gitops import Worktree
from fugue.core.reporting import Message
from fugue.core.work.batch import Batch, BatchUnit, PlanBatch
from fugue.core.work.config import WorkConfig
from fugue.core.work.size import Size
from fugue.core.work.unit.sdk_agents import PLAN_NAME, SdkUnitAgents
from fugue.errors import AgentError, FlowError, GitHubError
from fugue.models import FieldChange

CONFIG = WorkConfig()
PROMOTION = "PROMOTE M\nA decision is missing."


def plan(number: int) -> str:
    return (
        f"# Plan: Unit {number}\n\n"
        "## Context\n\nRead the code.\n\n"
        "## Changes\n\nImplement the unit.\n\n"
        "## Verification\n\nRun the tests."
    )


def section(number: int, body: str | None = None) -> str:
    return f"=== Unit #{number} ===\n{plan(number) if body is None else body}"


class BatchPlanning:
    def __init__(self, path: Path) -> None:
        self.parent = ticket(402, "Feature").model_copy(
            update={"body": "## Summary\n\nParent summary.\n\n## Solution\n\nUse batches."}
        )
        self.worktree = Worktree(
            path=path, branch="feature/batch", base="develop", new_branch=True, reused=False
        )
        self.github = MagicMock(spec=Github)
        self.github.config = SimpleNamespace(project=1)
        self.github.slug = "Folt-CLI/fugue"
        self.github.artifact = SimpleNamespace(
            find=AsyncMock(side_effect=lambda n, name: SimpleNamespace(body=f"Saved plan #{n}")),
            put=AsyncMock(return_value=SimpleNamespace(number=1)),
        )
        self.github.issue = SimpleNamespace(comment=AsyncMock())
        self.github.project = SimpleNamespace(
            set=AsyncMock(
                side_effect=lambda n, field, to: FieldChange(issue=n, field=field, value=to)
            )
        )
        self.run_job = AsyncMock(return_value="\n\n".join((section(5), section(6))))
        self.runner = MagicMock(spec=AgentRunner, run=self.run_job)
        self.reporter = RecordingReporter()

    def run(
        self,
        numbers: Sequence[int] = (5, 6),
        *,
        continued: Sequence[int] = (),
        status: str = CONFIG.todo_status,
        runner: AgentRunner | None = None,
        builds_on: Mapping[int, tuple[int, ...]] | None = None,
    ) -> dict[int, str]:
        units = tuple(
            BatchUnit(
                ticket(n, "Feature"),
                CONFIG.started_status if n in continued else status,
                Size.S,
                n in continued,
                builds_on=builds_on.get(n, ()) if builds_on else (),
            )
            for n in numbers
        )
        agents = SdkUnitAgents(
            runner if runner is not None else self.runner, Prompts(), self.github
        )
        return asyncio.run(
            PlanBatch(self.github, self.reporter).perform(
                Batch(units, (), ()),
                agents=agents,
                parent=self.parent,
                worktree=self.worktree,
                field=CONFIG.status_field,
                analysis_status=CONFIG.analysis_status,
                ready_status=CONFIG.ready_status,
            )
        )

    def job(self) -> Job:
        (invocation,) = self.run_job.await_args_list
        job = invocation.args[0]
        assert isinstance(job, Job)
        return job

    def check(self, answer: str) -> list[str]:
        check = self.job().check
        assert check is not None
        return check(answer)

    def assert_no_plans_or_status_moves(self) -> None:
        self.github.artifact.put.assert_not_awaited()
        self.github.project.set.assert_not_awaited()


@pytest.fixture
def planning(tmp_path: Path) -> BatchPlanning:
    return BatchPlanning(tmp_path)


def test_plans_three_new_units(planning: BatchPlanning) -> None:
    numbers = (5, 6, 7)
    planning.run_job.return_value = "\n\n".join(section(n) for n in reversed(numbers))
    changes = MagicMock()
    changes.attach_mock(planning.github.artifact.put, "put")
    changes.attach_mock(planning.github.project.set, "set_status")

    assert list(planning.run(numbers).items()) == [(n, plan(n)) for n in numbers]
    job = planning.job()
    assert job.role is Role.PLAN
    assert job.name == "plan #5, #6, #7"
    assert job.access is Access.READ_ONLY
    assert job.cwd == planning.worktree.path
    assert job.max_turns == 60
    assert job.timeout == 1800.0
    assert changes.mock_calls == [
        *(call.put(n, PLAN_NAME, plan(n), type="plan") for n in numbers),
        *(
            call.set_status(n, CONFIG.status_field, status)
            for n in numbers
            for status in (CONFIG.analysis_status, CONFIG.ready_status)
        ),
    ]


def test_input_order(planning: BatchPlanning) -> None:
    planning.run((7, 5, 6), continued=(7,))
    job = planning.job()
    assert job.input.startswith("Plan these 2 units, in this order: #5, #6.")
    assert "Parent summary." not in job.input
    assert job.input.count("Use batches.") == 1
    positions = [
        job.input.index(item)
        for item in (
            "Use batches.",
            "# Ticket #5:",
            "# Ticket #6:",
            "# Plan of #7: Ticket 7 (context, already planned)",
            "Saved plan #7",
        )
    ]
    assert positions == sorted(positions)
    assert job.max_turns == 60
    assert job.timeout == 1800.0


def test_check_missing_and_outside_unit(planning: BatchPlanning) -> None:
    planning.run((5, 6, 7), continued=(7,))
    problems = planning.check("\n".join((section(5), section(9), section(7))))
    assert len(problems) == 3
    assert any("#6" in problem and "missing" in problem for problem in problems)
    assert any("#9" in problem for problem in problems)
    assert any("#7" in problem for problem in problems)


def test_corrected_answer_saved(planning: BatchPlanning) -> None:
    adapter = FakeAdapter([section(9), "\n".join((section(5), section(6)))])
    runner = AgentRunner({"fake": adapter}, {Role.PLAN: "fake"})

    assert planning.run(runner=runner) == {5: plan(5), 6: plan(6)}
    (session,) = adapter.sessions
    assert len(session.sent) == 2
    for n in (5, 6, 9):
        assert f"#{n}" in session.sent[1]
    assert planning.github.artifact.put.await_args_list == [
        call(n, PLAN_NAME, plan(n), type="plan") for n in (5, 6)
    ]


def test_three_invalid_answers_stop(planning: BatchPlanning) -> None:
    adapter = FakeAdapter([section(5)])
    runner = AgentRunner({"fake": adapter}, {Role.PLAN: "fake"})

    with pytest.raises(AgentError, match="#6"):
        planning.run(runner=runner)

    (session,) = adapter.sessions
    assert len(session.sent) == 3
    planning.assert_no_plans_or_status_moves()
    planning.github.issue.comment.assert_not_awaited()


@pytest.mark.parametrize("promoted", [(6,), (5, 6)])
def test_promotion_stops_batch(planning: BatchPlanning, promoted: tuple[int, ...]) -> None:
    planning.run_job.return_value = "\n".join(
        section(n, PROMOTION if n in promoted else None) for n in (6, 5)
    )

    with pytest.raises(FlowError) as raised:
        planning.run()

    assert str(raised.value) == "\n\n".join(
        f"the plan agent says #{n} must be promoted:\n{PROMOTION}" for n in promoted
    )
    assert planning.github.issue.comment.await_args_list == [
        call(n, f"#{n} must be promoted to M.\n\nA decision is missing.") for n in promoted
    ]
    assert planning.job().role is Role.PLAN
    planning.assert_no_plans_or_status_moves()


def test_replans_unit_with_plan(planning: BatchPlanning) -> None:
    planning.run_job.return_value = section(5)
    assert planning.run((5,), status=CONFIG.ready_status) == {5: plan(5)}
    planning.github.artifact.put.assert_awaited_once_with(5, PLAN_NAME, plan(5), type="plan")


def test_all_continued_skips_planning(planning: BatchPlanning) -> None:
    assert planning.run(continued=(5, 6)) == {}
    planning.run_job.assert_not_awaited()
    planning.github.artifact.find.assert_not_awaited()
    planning.assert_no_plans_or_status_moves()


def test_continued_plan_not_changed(planning: BatchPlanning) -> None:
    assert planning.run((5, 6, 7), continued=(7,)) == {5: plan(5), 6: plan(6)}
    planning.github.artifact.find.assert_awaited_once_with(7, PLAN_NAME)
    assert planning.github.artifact.put.await_args_list == [
        call(n, PLAN_NAME, plan(n), type="plan") for n in (5, 6)
    ]
    assert [move.args[0] for move in planning.github.project.set.await_args_list] == [5, 5, 6, 6]


def test_promote_first_does_not_skip_check(planning: BatchPlanning) -> None:
    broken = plan(6).partition("## Verification")[0]
    adapter = FakeAdapter(
        ["\n".join((section(5, PROMOTION), section(6, broken))), planning.run_job.return_value]
    )
    runner = AgentRunner({"fake": adapter}, {Role.PLAN: "fake"})

    assert planning.run(runner=runner) == {5: plan(5), 6: plan(6)}

    (session,) = adapter.sessions
    assert len(session.sent) == 2
    assert "#6:" in session.sent[1]
    assert "verification" in session.sent[1]
    planning.github.issue.comment.assert_not_awaited()


def test_preamble_ignored(planning: BatchPlanning) -> None:
    planning.run()
    assert planning.check(f"Here are the plans.\n\n{section(5)}\n{section(6)}") == []


def test_duplicate_section(planning: BatchPlanning) -> None:
    planning.run()
    (problem,) = planning.check("\n".join((section(5), section(6), section(5))))
    assert "#5" in problem


def test_put_fails_moves_no_status(planning: BatchPlanning) -> None:
    planning.github.artifact.put.side_effect = [
        SimpleNamespace(number=1),
        GitHubError("put failed"),
    ]

    with pytest.raises(GitHubError, match="put failed"):
        planning.run()

    assert planning.github.artifact.put.await_args_list == [
        call(n, PLAN_NAME, plan(n), type="plan") for n in (5, 6)
    ]
    planning.github.project.set.assert_not_awaited()


def test_continued_without_plan(planning: BatchPlanning) -> None:
    planning.github.artifact.find.side_effect = None
    planning.github.artifact.find.return_value = None
    planning.run((5, 6, 7), continued=(7,))
    assert "# Plan of #7: Ticket 7 (context, already planned)\n\nThere is no plan." in (
        planning.job().input
    )


def test_promotion_post_fails(planning: BatchPlanning) -> None:
    planning.run_job.return_value = "\n".join((section(5, PROMOTION), section(6)))
    planning.github.issue.comment.side_effect = GitHubError("permission denied")

    with pytest.raises(FlowError, match="#5 must be promoted"):
        planning.run()

    warning = Message(
        text="Could not post the promotion note on #5: permission denied", level="warning"
    )
    assert warning in planning.reporter.events
    planning.assert_no_plans_or_status_moves()


def test_instructions_hold_batch_section(planning: BatchPlanning) -> None:
    planning.run()
    instructions = planning.job().instructions
    assert "=== Unit #<number> ===" in instructions
    assert "## The plan template" in instructions


@pytest.mark.parametrize("builds_on", [None, {6: (5,)}])
def test_builds_on_in_input(
    planning: BatchPlanning, builds_on: Mapping[int, tuple[int, ...]] | None
) -> None:
    planning.run(builds_on=builds_on)

    first, _, rest = planning.job().input.partition("\n\n")
    assert first == "Plan these 2 units, in this order: #5, #6."
    heading = "Units that build on earlier units of this batch:"
    if builds_on:
        assert rest.startswith(f"{heading}\n- #6 builds on #5\n\n")
    else:
        assert heading not in rest
