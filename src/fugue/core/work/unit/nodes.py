"""The steps of the unit flow, in the order they run.

A unit is a Task, a Test or a Documentation ticket (S or XS). Each step adapts a reusable action
to this flow's state and says where to go next. All the nodes of a flow live in one module, so
that steps that lead back to each other (a repair loop, later) can name each other without a
circular import.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar, cast

from pydantic_graph import BaseNode, End, GraphRunContext

from fugue.core.flow import (
    AskToFix,
    CloseDelivered,
    FlowDeps,
    LockBranch,
    MergePullRequest,
    MoveStatus,
    Naming,
    OpenPullRequest,
    PrepareBranch,
    ReadDetails,
    ReadParent,
    ReadTicket,
    RunGate,
    Step,
    UnitsLeft,
    WaitForChecks,
)
from fugue.core.gitops import Commits
from fugue.core.reporting import Ask, OutlineChanged, PlannedStep
from fugue.core.work.config import WorkConfig
from fugue.core.work.result import WorkResult
from fugue.core.work.route import Route, Tier
from fugue.core.work.size import UNIT_SIZES, Size
from fugue.core.work.unit.commit import CommitMessage
from fugue.core.work.unit.state import UnitState
from fugue.errors import FlowError

Deps = FlowDeps[WorkConfig]
Context = GraphRunContext[UnitState, Deps]


class UnitStep(Step[UnitState, Deps, WorkResult]):
    """The base of the steps of this flow: it only fixes the types.

    A step that belongs to the pipeline has a `stage`, its name there. `after` says what comes
    next in the unit's pipeline, so a step does not have to know the sizes."""

    stage: ClassVar[str] = ""

    def after(self, state: UnitState) -> Next:
        """The step after this one in the pipeline, or the end of the flow."""
        pipeline = state.pipeline
        at = pipeline.index(self.stage) + 1 if self.stage in pipeline else 0
        return cast(Next, STAGES[pipeline[at]]()) if at < len(pipeline) else Finish()


@dataclass
class ReadTicketNode(UnitStep):
    """Read the unit and what the project knows about it, and from its Size work out what the
    run will do."""

    name = "Read the ticket"

    async def act(self, state: UnitState, deps: Deps) -> str:
        state.ticket = await ReadTicket(deps.github, deps.reporter).perform(state.number)
        state.details = await ReadDetails(deps.github, deps.reporter).perform(state.number)
        if Route.tier(state.number, state.ticket.issue_type) is not Tier.UNIT:
            raise FlowError(
                f"#{state.number} is a {state.ticket.issue_type}, not a Task, Test or Documentation"
            )
        self._check_status(state, deps)
        state.size = await self._size(state, deps)
        state.pipeline = PIPELINES[state.size]
        await deps.reporter.report(OutlineChanged(steps=outline(deps.config, state.pipeline)))
        return f"#{state.ticket.number} {state.ticket.title}"

    @staticmethod
    def _check_status(state: UnitState, deps: Deps) -> None:
        """Work only starts on a ticket that is still to do. A ticket the project does not know
        has no status to check; moving the status will say so."""
        status = state.details.get("Status")
        if status and status != deps.config.todo_status:
            raise FlowError(
                f"#{state.number} is {status}: only a ticket that is {deps.config.todo_status} "
                f"can be started"
            )

    @staticmethod
    async def _size(state: UnitState, deps: Deps) -> Size:
        size = Size.parse(state.details.get("Size"))
        if size is None:
            answer = await deps.reporter.ask(
                Ask(
                    text=f"#{state.number} has no Size. Which Size is it?",
                    options=tuple(size.value for size in UNIT_SIZES),
                    default=Size.S.value,
                )
            )
            return Size(answer.value)
        if size not in UNIT_SIZES:
            raise FlowError(f"#{state.number} is {size}: a unit is XS or S")
        return size

    async def run(self, ctx: Context) -> ReadParentNode:
        await self.execute(ctx)
        return ReadParentNode()


@dataclass
class ReadParentNode(UnitStep):
    """A unit belongs to an M ticket: its branch, worktree and pull request are the M's."""

    name = "Check the parent"

    async def act(self, state: UnitState, deps: Deps) -> str:
        state.parent = await ReadParent(deps.github, deps.reporter).perform(state.read_ticket)
        return f"#{state.parent.number} {state.parent.title}"

    async def run(self, ctx: Context) -> LockBranchNode:
        await self.execute(ctx)
        return LockBranchNode()


@dataclass
class LockBranchNode(UnitStep):
    """Two runs must not work the same M's worktree at once."""

    name = "Lock the branch"

    async def act(self, state: UnitState, deps: Deps) -> str:
        branch = Naming(deps.config.slug_length).branch(state.read_parent)
        state.lock = await LockBranch(deps.github, deps.reporter).perform(
            branch, run_id=deps.run_id
        )
        return branch

    async def run(self, ctx: Context) -> PrepareBranchNode:
        await self.execute(ctx)
        return PrepareBranchNode()


@dataclass
class PrepareBranchNode(UnitStep):
    """The M's branch, brought up to date with origin, in its worktree."""

    name = "Prepare the branch"

    async def act(self, state: UnitState, deps: Deps) -> str:
        state.worktree = await PrepareBranch(deps.github, deps.reporter).perform(
            state.read_parent,
            base=deps.config.base_branch,
            root=deps.config.worktree_root,
            slug_length=deps.config.slug_length,
        )
        token = deps.github.config.token.get_secret_value()
        state.base_head = await Commits(state.worktree.path, token).head()
        return state.worktree.branch

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        return self.after(ctx.state)  # the first stage of the pipeline


class StatusStage(UnitStep):
    """A stage that moves the unit to a status of the project, named by a setting."""

    setting: ClassVar[str] = ""

    async def act(self, state: UnitState, deps: Deps) -> str:
        change = await MoveStatus(deps.github, deps.reporter).perform(
            state.number, field=deps.config.status_field, to=getattr(deps.config, self.setting)
        )
        if change is None:
            return "skipped"
        state.status = change.value
        return f"{change.field} = {change.value}"

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        return self.after(ctx.state)


@dataclass
class StartAnalysisNode(StatusStage):
    name = "Start the analysis"
    stage = "start_analysis"
    setting = "analysis_status"


@dataclass
class MarkReadyNode(StatusStage):
    name = "Mark ready for implementation"
    stage = "ready"
    setting = "ready_status"


@dataclass
class StartImplementationNode(StatusStage):
    name = "Start the implementation"
    stage = "start_implementation"
    setting = "started_status"


@dataclass
class MarkDoneNode(StatusStage):
    name = "Mark done"
    stage = "done"
    setting = "done_status"


@dataclass
class StartReviewNode(StatusStage):
    name = "Start the review"
    stage = "start_review"
    setting = "review_status"


@dataclass
class PlanNode(UnitStep):
    """Read the M's logic and plan the unit: what to change and where. Only the plan agent may
    promote a unit (XS to S, S to M)."""

    name = "Plan the unit"
    stage = "plan"

    async def act(self, state: UnitState, deps: Deps) -> str:
        return await state.agents.plan(state)

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        return self.after(ctx.state)


@dataclass
class ImplementNode(UnitStep):
    """The implementation agent changes the code and returns the commit's title and body. A
    commit message that breaks the rules goes back to the agent, a few times, before the run
    gives up."""

    name = "Implement the change"
    stage = "implement"
    TRIES = 3

    async def act(self, state: UnitState, deps: Deps) -> str:
        message = CommitMessage(state.read_ticket, state.read_parent)
        feedback = state.feedback
        for _ in range(self.TRIES):
            commit = await state.agents.implement(state, feedback)
            problems = message.problems(commit)
            if not problems:
                state.commit = commit
                state.feedback = ""
                return message.subject(commit)
            feedback = "Fix the commit message: " + "; ".join(problems)
        raise FlowError(f"the commit message is still wrong after {self.TRIES} tries: {problems}")

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        return self.after(ctx.state)


@dataclass
class CommitNode(UnitStep):
    """Commit the change in the worktree, before the gate runs. A unit that changed nothing has
    failed."""

    name = "Commit the change"
    stage = "commit"

    async def act(self, state: UnitState, deps: Deps) -> str:
        worktree = state.worktree
        if worktree is None or state.commit is None:
            raise FlowError("there is nothing to commit: no worktree or no commit message")
        commits = Commits(worktree.path, deps.github.config.token.get_secret_value())
        if not await commits.changes():
            raise FlowError(
                f"#{state.number} changed nothing: a unit must change something, so it has failed"
            )
        message = CommitMessage(state.read_ticket, state.read_parent).render(state.commit)
        sha = await commits.commit(message)
        state.commits.append(sha)
        return sha[:7]

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        return self.after(ctx.state)


@dataclass
class FixNode(UnitStep):
    """Something failed (the gate, the review, the CI): ask whether to go back and fix it. The
    answer may carry a note for the agent. The status goes back to S3 and the agent works on the
    feedback."""

    name = "Fix what failed"
    checkpoint = False  # it asks its own question

    async def act(self, state: UnitState, deps: Deps) -> str:
        note = await AskToFix(deps.github, deps.reporter).perform(state.reason, state.feedback)
        if note:
            state.feedback = f"{state.feedback}\n\nNote from the developer: {note}".strip()
        return "back to the implementation"

    async def run(self, ctx: Context) -> StartImplementationNode:
        await self.execute(ctx)
        return StartImplementationNode()


@dataclass
class ReviewNode(UnitStep):
    """Read the unit's commits as a reviewer: a blocking finding goes back to be fixed."""

    name = "Review the change"
    stage = "review"

    async def act(self, state: UnitState, deps: Deps) -> str:
        review = await state.agents.review(state)
        if not review.blocking:
            state.reason = ""
            return "no blocking findings"
        state.reason = f"The review found {len(review.blocking)} blocking finding(s)"
        state.feedback = "\n".join(f"- {finding}" for finding in review.blocking)
        return state.reason

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        return FixNode() if ctx.state.reason else self.after(ctx.state)


@dataclass
class GateNode(UnitStep):
    """Run the checks the repository asks for, in the worktree. Every check runs. If one fails,
    the results go back to the implementation."""

    name = "Run the gate"
    stage = "gate"

    @classmethod
    def parts(cls, config: Any) -> tuple[str, ...]:
        return tuple(config.gate)

    async def act(self, state: UnitState, deps: Deps) -> str:
        state.reason = ""
        checks = deps.config.gate
        if not checks:
            return "no checks set"
        worktree = state.worktree
        if worktree is None:
            raise FlowError("there is no worktree to run the gate in")
        state.gate = await RunGate(deps.github, deps.reporter).perform(
            self.name, checks, worktree.path, timeout=deps.config.gate_timeout
        )
        if state.gate.passed:
            return f"{len(state.gate.checks)} checks passed"
        failed = ", ".join(check.name for check in state.gate.failed)
        state.reason = f"The gate failed: {failed}"
        state.feedback = "\n\n".join(
            f"## {check.name}\n`{check.command}` exited {check.exit_code}\n\n"
            f"{(check.stderr or check.stdout)[-3000:]}"
            for check in state.gate.failed
        )
        return state.reason

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        return FixNode() if ctx.state.reason else self.after(ctx.state)


@dataclass
class PushNode(UnitStep):
    """Push the M's branch and open its pull request, or add this unit to the one that is open."""

    name = "Push and open the pull request"
    stage = "push"

    async def act(self, state: UnitState, deps: Deps) -> str:
        worktree = state.worktree
        if worktree is None:
            raise FlowError("there is no worktree to push from")
        commits = Commits(worktree.path, deps.github.config.token.get_secret_value())
        state.pull = await OpenPullRequest(deps.github, deps.reporter).perform(
            commits,
            branch=worktree.branch,
            base=worktree.base,
            parent=state.read_parent,
            unit=state.read_ticket,
        )
        return f"#{state.pull.number}"

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        return self.after(ctx.state)


@dataclass
class WaitForChecksNode(UnitStep):
    """Wait for the pull request's checks on the pushed commit. A failure goes back to the
    implementation."""

    name = "Wait for the checks"
    stage = "checks"

    async def act(self, state: UnitState, deps: Deps) -> str:
        state.reason = ""
        if state.pull is None or not state.commits:
            raise FlowError("there is no pull request to wait for")
        state.checks = await WaitForChecks(deps.github, deps.reporter).perform(
            state.pull.number,
            state.commits[-1],
            timeout=deps.config.ci_timeout,
            interval=deps.config.ci_interval,
            grace=deps.config.ci_grace,
        )
        if not state.checks.waited:
            return "no checks"
        if state.checks.passed:
            return f"{len(state.checks.checks)} checks passed"
        failed = ", ".join(check.name for check in state.checks.failed)
        state.reason = f"The checks failed: {failed}"
        state.feedback = "\n".join(
            f"- {check.name}: {check.conclusion} {check.url}" for check in state.checks.failed
        )
        return state.reason

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        return FixNode() if ctx.state.reason else self.after(ctx.state)


@dataclass
class MergeNode(UnitStep):
    """The last unit of an M merges the M's pull request, after asking, and then the tickets are
    closed with their Disposition. A unit that is not the last one only says how many are left."""

    name = "Merge the pull request"
    stage = "merge"

    async def act(self, state: UnitState, deps: Deps) -> str:
        pull = state.pull
        if pull is None:
            raise FlowError("there is no pull request to merge")
        left = await UnitsLeft(deps.github, deps.reporter).perform(
            state.read_parent,
            state.read_ticket,
            field=deps.config.status_field,
            done=deps.config.done_status,
        )
        if left:
            return f"{len(left)} units left: " + ", ".join(f"#{unit.number}" for unit in left)
        state.pull = await MergePullRequest(deps.github, deps.reporter).perform(pull)
        config = deps.config
        closed = await CloseDelivered(deps.github, deps.reporter).perform(
            state.read_parent,
            field=config.disposition_field,
            unit_disposition=config.unit_disposition,
            parent_disposition=config.parent_disposition,
            done_field=config.status_field,
            done=config.done_status,
        )
        return f"merged, closed {len(closed)} tickets"

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        return self.after(ctx.state)


@dataclass
class Finish(BaseNode[UnitState, Deps, WorkResult]):
    """The end of the flow: gather what the run left behind."""

    async def run(self, ctx: Context) -> End[WorkResult]:
        state = ctx.state
        return End(
            WorkResult(
                repository=ctx.deps.github.slug,
                ticket=state.read_ticket,
                parent=state.parent,
                status=state.status,
                worktree=state.worktree,
                gate=state.gate,
                pull=state.pull,
            )
        )


Next = (
    StartAnalysisNode
    | PlanNode
    | MarkReadyNode
    | StartImplementationNode
    | ImplementNode
    | CommitNode
    | GateNode
    | PushNode
    | WaitForChecksNode
    | MarkDoneNode
    | MergeNode
    | FixNode
    | StartReviewNode
    | ReviewNode
    | Finish
)

STAGES: dict[str, type[UnitStep]] = {
    "start_analysis": StartAnalysisNode,
    "plan": PlanNode,
    "ready": MarkReadyNode,
    "start_implementation": StartImplementationNode,
    "start_review": StartReviewNode,
    "commit": CommitNode,
    "push": PushNode,
    "checks": WaitForChecksNode,
    "done": MarkDoneNode,
    "merge": MergeNode,
    "implement": ImplementNode,
    "gate": GateNode,
    "review": ReviewNode,
}

_BUILD = (
    "start_analysis",
    "plan",
    "ready",
    "start_implementation",
    "implement",
    "commit",
    "gate",
    "push",
)

PIPELINES: dict[Size, tuple[str, ...]] = {
    Size.XS: (*_BUILD, "checks", "done", "merge"),
    Size.S: (*_BUILD, "start_review", "review", "checks", "done", "merge"),
}
"""What a unit goes through once its worktree is ready, by Size. Both are planned, because the
plan is where the unit learns what to change and where; only S is reviewed. The status stages
move the unit through S1 (planned), S2 (plan written: the run stops before the next step, as it
does before every step), S3 (implemented) and S4 (reviewed)."""

PREFIX: tuple[type[UnitStep], ...] = (
    ReadTicketNode,
    ReadParentNode,
    LockBranchNode,
    PrepareBranchNode,
)
"""The steps every unit starts with."""


def outline(config: Any, pipeline: tuple[str, ...]) -> tuple[PlannedStep, ...]:
    """The steps a run with this pipeline goes through, as a checklist lists them."""
    nodes = [*PREFIX, *(STAGES[stage] for stage in pipeline)]
    return tuple(PlannedStep(name=node.name, parts=node.parts(config)) for node in nodes)


__all__: list[Any] = [
    "PIPELINES",
    "PREFIX",
    "STAGES",
    "CommitNode",
    "Finish",
    "FixNode",
    "GateNode",
    "ImplementNode",
    "LockBranchNode",
    "MarkDoneNode",
    "MarkReadyNode",
    "MergeNode",
    "PlanNode",
    "PrepareBranchNode",
    "PushNode",
    "ReadParentNode",
    "ReadTicketNode",
    "ReviewNode",
    "StartAnalysisNode",
    "StartImplementationNode",
    "StartReviewNode",
    "StatusStage",
    "UnitStep",
    "WaitForChecksNode",
]
