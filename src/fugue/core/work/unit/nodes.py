"""The steps of the unit flow, in the order they run.

A unit is a Task, a Test or a Documentation ticket (S or XS). Each step adapts a reusable action
to this flow's state and says where to go next. All the nodes of a flow live in one module, so
that steps that lead back to each other (a repair loop, later) can name each other without a
circular import.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date
from typing import Any, ClassVar, cast

from githubkit.exception import RequestError
from pydantic_graph import BaseNode, End, GraphRunContext

from fugue.core.flow import (
    AskToFix,
    FlowDeps,
    LockBranch,
    MoveStatus,
    Naming,
    OpenPullRequest,
    PrepareBranch,
    ReadBlockers,
    ReadDetails,
    ReadParent,
    ReadTicket,
    RunCommand,
    StartParent,
    Step,
    WaitForChecks,
)
from fugue.core.gitops import Commits
from fugue.core.reporting import (
    DECISION,
    Ask,
    Chat,
    Message,
    OutlineChanged,
    PullRequestReady,
)
from fugue.core.work.config import WorkConfig
from fugue.core.work.result import WorkResult
from fugue.core.work.route import Route, Tier
from fugue.core.work.size import UNIT_SIZES, Size
from fugue.core.work.unit.commit import CommitMessage
from fugue.core.work.unit.constraint_note import ConstraintNote
from fugue.core.work.unit.custom_steps import CustomAgentStep, CustomCommandStep
from fugue.core.work.unit.decision import Decision
from fugue.core.work.unit.decision_table import DecisionTable, RecordedDecision
from fugue.core.work.unit.state import UnitState
from fugue.core.work.unit.verification import Verification
from fugue.errors import FlowError, FlowStopped, GitHubError

Deps = FlowDeps[WorkConfig]
Context = GraphRunContext[UnitState, Deps]


class UnitStep(Step[UnitState, Deps, WorkResult]):
    """A step of the unit flow, identified by its stage key."""

    stage: ClassVar[str] = ""

    @classmethod
    def display_name(cls, occurrence: int) -> str:
        return cls.name if occurrence == 1 else f"{cls.name} {occurrence}"

    @staticmethod
    def next_at(state: UnitState, position: int) -> Next:
        state.next_position = position
        if position == len(state.pipeline):
            return Finish()
        node, _ = PipelineStep.at(state, position)
        return cast(Next, node)


class PipelineStep(UnitStep):
    """Run a scheduled stage, reselecting it if its checkpoint is withdrawn."""

    @staticmethod
    def at(state: UnitState, position: int) -> tuple[PipelineStep, str]:
        step = state.pipeline[position]
        if isinstance(step, CustomAgentStep):
            return CustomAgentNode(step), step.display_name(position + 1)
        if isinstance(step, CustomCommandStep):
            return CustomCommandNode(step), step.display_name(position + 1)
        node = STAGES[step]()
        return node, node.display_name(state.stage_occurrence(step))

    async def run(self, ctx: Context) -> Next:
        from fugue.core.work.unit.step_list import UnitStepList

        state = ctx.state
        deps = ctx.deps
        position = state.next_position
        changed = state.pause_changed = asyncio.Event()
        try:
            while True:
                if deps.run is not None:
                    await deps.run.wait_for_conversation_writes()
                await UnitStepList.schedule_verification(state, deps.config, deps.reporter)
                changed.clear()
                if position < len(state.pipeline) and Verification.skips(
                    state.pipeline[position],
                    push_enabled=state.push_enabled,
                ):
                    return self.next_at(state, position + 1)
                node, name = (
                    self.at(state, position)
                    if position < len(state.pipeline)
                    else (None, "Finish the run")
                )
                if not await deps.checkpoint.pass_(name, changed=changed):
                    continue
                if deps.run is not None:
                    await deps.run.wait_for_conversation_writes()
                if not changed.is_set():
                    break
        finally:
            state.pause_changed = None
        if node is None:
            return self.next_at(state, position)
        state.started = max(state.started, position + 1)
        if node.stage == ImplementNode.stage:
            state.implementation_position = position
        state.verification = state.verification.after(state.pipeline[position])
        await node.perform(ctx, name)
        return node.after(state)

    def after(self, state: UnitState) -> Next:
        return self.next_at(state, state.next_position + 1)


@dataclass
class ReadTicketNode(UnitStep):
    """Read the unit and what the project knows about it, and from its Size work out what the
    run will do."""

    name = "Read the ticket"
    stage = "read_ticket"

    @classmethod
    def parts(cls, config: Any) -> tuple[str, ...]:
        return (*ReadTicket.PARTS, *ReadDetails.PARTS, *ReadBlockers.PARTS)

    async def act(self, state: UnitState, deps: Deps) -> str:
        state.ticket = await ReadTicket(deps.github, deps.reporter).perform(state.number)
        state.details = await ReadDetails(deps.github, deps.reporter).perform(state.number)
        if Route.tier(state.number, state.ticket.issue_type) is not Tier.UNIT:
            raise FlowError(
                f"#{state.number} is a {state.ticket.issue_type}, not a Task, Test or Documentation"
            )
        self._check_status(state, deps)
        await ReadBlockers(deps.github, deps.reporter).perform(
            state.number,
            status_field=deps.config.status_field,
            done_status=deps.config.done_status,
        )
        state.size = await self._size(state, deps)
        pipeline = PIPELINES[state.size]
        if state.continuing:
            await self._ask_to_continue(state, deps)
            pipeline = pipeline[pipeline.index(StartImplementationNode.stage) :]
        state.pipeline = pipeline
        from fugue.core.work.unit.step_list import UnitStepList

        # The default checklist only adds the conditional fix step when a repair is needed.
        steps = UnitStepList.from_pipeline(state.pipeline).outline(deps.config)[:-1]
        await deps.reporter.report(OutlineChanged(steps=steps))
        return f"#{state.ticket.number} {state.ticket.title}"

    @staticmethod
    def _check_status(state: UnitState, deps: Deps) -> None:
        """Work starts on a ticket that is still to do, and continues on one that is in
        implementation or in review. A ticket the project does not know has no status to check;
        moving the status will say so."""
        config = deps.config
        status = state.details.get("Status")
        state.continuing = status in (config.started_status, config.review_status)
        if status and status != config.todo_status and not state.continuing:
            raise FlowError(
                f"#{state.number} is {status}: only a ticket that is {config.todo_status} "
                f"can be started, and one that is {config.started_status} or "
                f"{config.review_status} can be continued"
            )

    @staticmethod
    async def _ask_to_continue(state: UnitState, deps: Deps) -> None:
        status = state.details.get("Status")
        answer = await deps.reporter.ask(
            Ask(text=f"#{state.number} is {status}. Continue it?", default="no")
        )
        if answer.value != "yes":
            raise FlowStopped(f"#{state.number} was not continued.")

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
    """A unit may belong to an M ticket: its branch, worktree and pull request are the M's. A unit
    with no M, including one under an Epic or L grouping, is its own delivery, with a branch
    and a pull request of its own."""

    name = "Check the parent"
    stage = "read_parent"

    @classmethod
    def parts(cls, config: Any) -> tuple[str, ...]:
        return ReadParent.PARTS

    async def act(self, state: UnitState, deps: Deps) -> str:
        state.parent = await ReadParent(deps.github, deps.reporter).perform(state.read_ticket)
        if state.parent is None:
            return "none: the unit is its own delivery"
        return f"#{state.parent.number} {state.parent.title}"

    async def run(self, ctx: Context) -> LockBranchNode:
        await self.execute(ctx)
        return LockBranchNode()


@dataclass
class LockBranchNode(UnitStep):
    """Two runs must not work the same M's worktree at once."""

    name = "Lock the branch"
    stage = "lock_branch"

    async def act(self, state: UnitState, deps: Deps) -> str:
        branch = Naming(deps.config.slug_length).branch(state.owner)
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
    stage = "prepare_branch"

    async def act(self, state: UnitState, deps: Deps) -> str:
        state.worktree = await PrepareBranch(deps.github, deps.reporter).perform(
            state.owner,
            base=deps.config.base_branch,
            root=deps.config.worktree_root,
            slug_length=deps.config.slug_length,
            ahead=state.continuing,
        )
        token = deps.github.config.token.get_secret_value()
        commits = Commits(state.worktree.path, token)
        if state.continuing:
            state.base_head, state.others = await commits.unit_range(
                state.worktree.base, None if state.parent is None else state.number
            )
            state.pull = await deps.github.pr.for_branch(state.worktree.branch)
            state.feedback = "\n\n".join(await state.agents.open_findings(state))
        else:
            state.base_head = await commits.head()
        if deps.run is not None:

            async def committed() -> None:
                from fugue.core.work.unit.step_list import UnitStepList

                state.verification = Verification.COMMITS
                if state.pause_changed is not None:
                    await UnitStepList.schedule_verification(state, deps.config, deps.reporter)

            deps.run.prepare_conversation_writes(
                state.worktree.path,
                CommitMessage(state.read_ticket, state.parent),
                on_commit=committed,
            )
        return state.worktree.branch

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        if ctx.state.continuing:
            return PendingDecisionsNode()
        return self.next_at(ctx.state, 0)


class StatusStage(PipelineStep):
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


@dataclass
class StartAnalysisNode(StatusStage):
    name = "Start the analysis"
    stage = "start_analysis"
    setting = "analysis_status"

    async def act(self, state: UnitState, deps: Deps) -> str:
        """Move the unit to S1, and its M from S2 to S3 when this is the M's first unit."""
        note = await super().act(state, deps)
        moved = await StartParent(deps.github, deps.reporter).perform(
            state.parent,
            field=deps.config.status_field,
            ready=deps.config.ready_status,
            started=deps.config.started_status,
        )
        return f"{note}; #{state.parent.number} = {moved.value}" if state.parent and moved else note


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
class PlanNode(PipelineStep):
    """Read the M ticket and plan the unit: what to change and where. Only the plan agent may
    promote a unit (XS to S, S to M)."""

    name = "Plan the unit"
    stage = "plan"

    async def act(self, state: UnitState, deps: Deps) -> str:
        return await state.agents.plan(state, deps.reporter)


@dataclass
class ImplementNode(PipelineStep):
    """The implementation agent changes the code and commits it in the worktree. What it
    committed is checked in the next step, and sent back if it is wrong."""

    name = "Implement the change"
    stage = "implement"
    PARTS = ("Run the implementation agent",)

    @classmethod
    def parts(cls, config: Any) -> tuple[str, ...]:
        return cls.PARTS

    async def act(self, state: UnitState, deps: Deps) -> str:
        async with self.part(deps, self.PARTS[0]):
            message = await state.agents.implement(state, state.feedback, deps.reporter)
        state.decision = Decision.parse(message)
        if state.decision is not None:
            return "needs a decision"
        state.feedback = ""
        return ""

    def after(self, state: UnitState) -> Next:
        if state.decision is not None:
            return DecisionNode()
        return super().after(state)


@dataclass
class CheckCommitsNode(PipelineStep):
    """Check what the agent committed: that there is something, that every message follows the
    rules, that nothing is left uncommitted and that the history before this run is intact. A
    unit that changed nothing has failed. Anything else wrong goes back to the agent, a few
    times, before the run gives up."""

    name = "Check the commits"
    stage = "check_commits"
    TRIES = 3
    PARTS = (
        "Look for new commits",
        "Check each message",
        "Check nothing is left over",
        "Check the history",
    )

    @classmethod
    def parts(cls, config: Any) -> tuple[str, ...]:
        return cls.PARTS

    async def act(self, state: UnitState, deps: Deps) -> str:
        worktree = state.worktree
        if worktree is None:
            raise FlowError("there is no worktree to check")
        commits = Commits(worktree.path, deps.github.config.token.get_secret_value())
        state.reason = ""
        async with self.part(deps, self.PARTS[3]):
            if not await commits.is_ancestor(state.base_head):
                raise FlowError(
                    f"the history before this run was rewritten in {worktree.path}: "
                    f"{state.base_head[:7]} is no longer part of {worktree.branch}"
                )
        async with self.part(deps, self.PARTS[0]) as part:
            state.commits = [
                commit
                for commit in await commits.since(state.base_head)
                if commit.sha not in state.others
            ]
            leftover = await commits.changes()
            part.detail = f"{len(state.commits)} commits"
            if not state.commits and not leftover:
                raise FlowError(
                    f"#{state.number} changed nothing: a unit must change something, "
                    f"so it has failed"
                )
        problems: list[str] = []
        message = CommitMessage(state.read_ticket, state.parent)
        async with self.part(deps, self.PARTS[1]) as part:
            for commit in state.commits:
                problems += message.problems(commit)
            part.detail = f"{len(problems)} problems" if problems else ""
        async with self.part(deps, self.PARTS[2]) as part:
            if leftover:
                problems.append(
                    "These files are uncommitted: " + ", ".join(leftover) + ". Check that they "
                    "really are leftovers of your work and delete them, or commit what belongs."
                )
                part.detail = f"{len(leftover)} files"
        position = state.next_position
        if not problems:
            state.format_tries.pop(position, None)
            return f"{len(state.commits)} commits"
        tries = state.format_tries.get(position, 0) + 1
        state.format_tries[position] = tries
        if tries >= self.TRIES:
            raise FlowError(
                f"the commits are still wrong after {self.TRIES} tries: " + "; ".join(problems)
            )
        state.reason = "The commits are not right"
        state.feedback = (
            "Fix the commits (amend or reword them, they are not pushed):\n"
            + "\n".join(f"- {problem}" for problem in problems)
        )
        return state.reason

    def after(self, state: UnitState) -> Next:
        return (
            self.next_at(state, state.implementation_position)
            if state.reason
            else super().after(state)
        )


def back_to_implementation(state: UnitState) -> Next:
    """The step the run goes back to for another implementation: the status stage before it,
    or the implementation itself."""
    position = state.implementation_position
    for index in reversed(range(position)):
        stage = state.pipeline[index]
        if stage == ImplementNode.stage:
            break
        if stage == StartImplementationNode.stage:
            position = index
            break
    return UnitStep.next_at(state, position)


@dataclass
class FixNode(UnitStep):
    """Ask whether to go back and fix a failed custom command, review finding or CI check. The
    answer may carry a note for the agent. The status goes back to S3 and the agent works on the
    feedback."""

    name = "Fix what failed"
    stage = "fix"
    checkpoint = False  # it asks its own question

    async def act(self, state: UnitState, deps: Deps) -> str:
        note = await AskToFix(deps.github, deps.reporter).perform(state.reason, state.feedback)
        if note:
            state.feedback = f"{state.feedback}\n\nNote from the developer: {note}".strip()
        return "back to the implementation"

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        return back_to_implementation(ctx.state)


@dataclass
class DecisionNode(UnitStep):
    """Record a decision an agent raised, ask the developer, and go back to the implementation
    with the answer. The row on the unit's ticket is written first. With nobody to ask, the run
    prints the decision and stops. The step does not move the unit's status."""

    name = "Decision for the developer"
    checkpoint = False  # it asks its own question
    STOP = "Stop"
    OTHER = "Write an answer"

    async def act(self, state: UnitState, deps: Deps) -> str:
        decision = state.decision
        if decision is None:
            raise FlowError("there is no decision to ask")
        reporter = deps.reporter
        table = DecisionTable(deps.github)
        try:
            recorded = await table.write_pending(state.number, decision)
        except (GitHubError, RequestError) as error:
            await reporter.report(Message(text=self.printed(state.number, decision)))
            raise FlowError(f"the decision is not on #{state.number}: {error}") from error
        await self.settle(state, deps, decision, recorded)
        state.decision = None
        return "answered"

    async def settle(
        self, state: UnitState, deps: Deps, decision: Decision, recorded: RecordedDecision
    ) -> None:
        """Ask a recorded decision, or print it and stop when nobody can answer. Record the
        answer, add it under its M constraint and put it in the feedback."""
        reporter = deps.reporter
        table = DecisionTable(deps.github)
        if not reporter.can_converse:
            await reporter.report(Message(text=self.printed(state.number, decision)))
            raise FlowStopped(f"Stopped: #{state.number} waits for the developer's decision.")
        question: Ask | Chat
        if decision.malformed:
            question = Chat(
                text=decision.question or self.name, body=decision.body, tags=(DECISION,)
            )
        else:
            detail = [f"Recommended: {decision.recommended}. {decision.reason}".strip()]
            if decision.constraint is not None:
                detail.append(f"This touches constraint C{decision.constraint} of the M.")
            question = Ask(
                text=decision.question,
                body="\n\n".join(detail),
                options=(*decision.choices, self.STOP),
                default=decision.recommended or "",
                other=self.OTHER,
                tags=(DECISION,),
            )
        answer = await reporter.ask(question)
        if isinstance(question, Ask) and not answer.other and answer.value == self.STOP:
            raise FlowStopped(f"Stopped: the decision on #{state.number} stays pending.")
        text = answer.value
        recommended = not decision.malformed and not answer.other and text == decision.recommended
        try:
            await table.answer(state.number, recorded, text, recommended)
        except (GitHubError, RequestError, FlowError) as error:
            await reporter.report(
                Message(
                    text=f"The answer to “{decision.question}” was not recorded on "
                    f"#{state.number}: {error}",
                    level="warning",
                )
            )
        if decision.constraint is not None:
            await ConstraintNote(deps.github, reporter).add(
                state.number, state.parent, decision.constraint, text, date.today()
            )
        state.ticket = await deps.github.issue.get(state.number)
        note = f"Decision: {decision.question or 'the agent raised a decision'}\nAnswer: {text}"
        state.feedback = f"{note}\n\n{state.feedback}" if state.feedback else note

    @staticmethod
    def printed(number: int, decision: Decision) -> str:
        """The decision as text, with the command that answers it."""
        lines = ["Decision for the developer", ""]
        if decision.malformed:
            lines += [decision.body or "(the agent's decision block is empty)"]
        else:
            lines += [decision.question, ""]
            lines += [f"{n}. {choice}" for n, choice in enumerate(decision.choices, 1)]
            lines += ["", f"Recommended: {decision.recommended}. {decision.reason}".strip()]
            if decision.constraint is not None:
                lines += [f"Constraint: C{decision.constraint}"]
        lines += ["", f"Answer it by running `fugue work {number}` in a terminal."]
        return "\n".join(lines)

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        return back_to_implementation(ctx.state)


@dataclass
class PendingDecisionsNode(UnitStep):
    """In a continued run, ask every decision still pending on the unit's ticket, oldest first,
    before any agent runs. Each row is already on the ticket, so none is written again. With
    nobody to ask, or when the developer stops, the rest stay pending."""

    name = "Pending decisions"
    checkpoint = False  # it asks its own questions

    async def act(self, state: UnitState, deps: Deps) -> str:
        pending = await DecisionTable(deps.github).pending(state.number)
        for recorded in pending:
            await DecisionNode().settle(state, deps, recorded.decision, recorded)
        return f"answered {len(pending)}" if pending else "none"

    async def run(self, ctx: Context) -> Next:
        await self.execute(ctx)
        return self.next_at(ctx.state, 0)


@dataclass
class ReviewNode(PipelineStep):
    """Read the unit's commits as a reviewer: a blocking finding goes back to be fixed."""

    name = "Review the change"
    stage = "review"

    async def act(self, state: UnitState, deps: Deps) -> str:
        review = await state.agents.review(state, deps.reporter)
        state.non_blocking = review.non_blocking
        state.decision = review.decision
        if not review.blocking:
            state.reason = ""
            if review.non_blocking:
                await deps.reporter.report(
                    Message(
                        text=f"{len(review.non_blocking)} non-blocking findings to file later "
                        f"(filing them is not built yet):\n"
                        + "\n".join(f"- {finding}" for finding in review.non_blocking),
                        level="warning",
                    )
                )
            return "needs a decision" if review.decision else "no blocking findings"
        state.reason = f"The review found {len(review.blocking)} blocking finding(s)"
        feedback = "\n\n".join(review.blocking)
        if review.non_blocking:
            feedback += "\n\nAlso fix these non-blocking points:\n" + "\n".join(
                f"- {point}" for point in review.non_blocking
            )
        state.feedback = feedback
        return state.reason

    def after(self, state: UnitState) -> Next:
        if state.decision is not None:
            return DecisionNode()
        return FixNode() if state.reason else super().after(state)


@dataclass
class CustomAgentNode(PipelineStep):
    """Run a work agent with a developer-confirmed instruction."""

    name = "Run a custom agent"
    step: CustomAgentStep

    async def act(self, state: UnitState, deps: Deps) -> str:
        position = state.next_position
        attempt = state.custom_agent_attempts.get(position, 0) + 1
        state.custom_agent_attempts[position] = attempt
        # A repair can run this step again while the previous session is still available.
        name = (
            self.step.display_name(position + 1)
            if attempt == 1
            else f"Custom agent {position + 1} (attempt {attempt}): {self.step.title}"
        )
        await state.agents.custom(state, self.step, name, deps.reporter)
        return ""


@dataclass
class CustomCommandNode(PipelineStep):
    """Run one developer-confirmed command in the worktree."""

    name = "Run a custom command"
    step: CustomCommandStep

    async def act(self, state: UnitState, deps: Deps) -> str:
        state.reason = ""
        worktree = state.worktree
        if worktree is None:
            raise FlowError("there is no worktree to run the custom command in")
        check = await RunCommand(deps.github, deps.reporter).perform(
            self.step.display_name(state.next_position + 1),
            self.step.name,
            self.step.command,
            worktree.path,
            timeout=deps.config.command_timeout,
        )
        if check.passed:
            return check.detail
        state.reason = f"The custom command failed: {check.name}"
        state.feedback = (
            f"## {check.name}\n`{check.command}` ({check.detail})\n\n"
            f"{(check.stderr or check.stdout)[-3000:]}"
        )
        return state.reason

    def after(self, state: UnitState) -> Next:
        return FixNode() if state.reason else super().after(state)


@dataclass
class PushNode(PipelineStep):
    """Push the M's branch and open its pull request, or add this unit to the one that is open."""

    name = "Push and open the pull request"
    stage = "push"

    @classmethod
    def parts(cls, config: Any) -> tuple[str, ...]:
        return OpenPullRequest.PARTS

    async def act(self, state: UnitState, deps: Deps) -> str:
        worktree = state.worktree
        if worktree is None:
            raise FlowError("there is no worktree to push from")
        commits = Commits(worktree.path, deps.github.config.token.get_secret_value())
        state.pull = await OpenPullRequest(deps.github, deps.reporter).perform(
            commits,
            branch=worktree.branch,
            base=worktree.base,
            owner=state.owner,
            unit=state.read_ticket,
        )
        await deps.reporter.report(PullRequestReady(pull=state.pull))
        return f"#{state.pull.number}"


@dataclass
class WaitForChecksNode(PipelineStep):
    """Wait for the pull request's checks on the pushed commit. A failure goes back to the
    implementation."""

    name = "Wait for the checks"
    stage = "checks"

    async def act(self, state: UnitState, deps: Deps) -> str:
        state.reason = ""
        worktree = state.worktree
        if state.pull is None or worktree is None or not state.commits:
            raise FlowError("there is no pull request to wait for")
        token = deps.github.config.token.get_secret_value()
        wait = WaitForChecks(deps.github, deps.reporter)
        state.checks = await wait.perform(
            state.pull.number,
            await Commits(worktree.path, token).head(),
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
        state.feedback = await wait.failure_log(state.checks)
        return state.reason

    def after(self, state: UnitState) -> Next:
        return FixNode() if state.reason else super().after(state)


@dataclass
class Finish(BaseNode[UnitState, Deps, WorkResult]):
    """The end of the flow: gather what the run left behind."""

    async def run(self, ctx: Context) -> End[WorkResult] | Next:
        from fugue.core.work.unit.step_list import UnitStepList

        state = ctx.state
        deps = ctx.deps
        if deps.run is not None:
            await deps.run.wait_for_conversation_writes()
        await UnitStepList.schedule_verification(state, deps.config, deps.reporter)
        if state.next_position < len(state.pipeline):
            return UnitStep.next_at(state, state.next_position)
        state.schedule_closed = True
        if deps.run is not None:
            await deps.run.stop_conversation_writes()
        return End(
            WorkResult(
                repository=ctx.deps.github.slug,
                ticket=state.read_ticket,
                parent=state.parent,
                status=state.status,
                worktree=state.worktree,
                pull=state.pull,
            )
        )


Next = (
    StartAnalysisNode
    | PlanNode
    | MarkReadyNode
    | StartImplementationNode
    | ImplementNode
    | CheckCommitsNode
    | CustomAgentNode
    | CustomCommandNode
    | PushNode
    | WaitForChecksNode
    | MarkDoneNode
    | FixNode
    | DecisionNode
    | PendingDecisionsNode
    | StartReviewNode
    | ReviewNode
    | Finish
)

STAGES: dict[str, type[PipelineStep]] = {
    "start_analysis": StartAnalysisNode,
    "plan": PlanNode,
    "ready": MarkReadyNode,
    "start_implementation": StartImplementationNode,
    "start_review": StartReviewNode,
    "check_commits": CheckCommitsNode,
    "push": PushNode,
    "checks": WaitForChecksNode,
    "done": MarkDoneNode,
    "implement": ImplementNode,
    "review": ReviewNode,
}

_BUILD = (
    "start_analysis",
    "plan",
    "ready",
    "start_implementation",
    "implement",
    "check_commits",
    "push",
)

PIPELINES: dict[Size, tuple[str, ...]] = {
    Size.XS: (*_BUILD, "checks", "done"),
    Size.S: (*_BUILD, "start_review", "review", "checks", "done"),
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


__all__: list[Any] = [
    "PIPELINES",
    "PREFIX",
    "STAGES",
    "CheckCommitsNode",
    "DecisionNode",
    "Finish",
    "FixNode",
    "ImplementNode",
    "LockBranchNode",
    "MarkDoneNode",
    "MarkReadyNode",
    "PendingDecisionsNode",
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
