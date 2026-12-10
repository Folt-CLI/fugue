"""The steps of a run through an M's batches."""

from __future__ import annotations

from dataclasses import dataclass

from githubkit.exception import RequestError
from pydantic_graph import End, GraphRunContext

from fugue.core.flow import FlowDeps, LockBranch, Naming, PrepareBranch, ReadTicket, Step
from fugue.core.flow.actions.move_status import MoveStatus
from fugue.core.flow.actions.start_parent import StartParent
from fugue.core.gitops import Commits
from fugue.core.gitops.commits import UNIT_TAG
from fugue.core.reporting import Ask, Message
from fugue.core.work.batch import (
    BuildBatch,
    FinishBatch,
    FixBatch,
    PickBatch,
    PlanBatch,
    PushBatch,
    ReviewBatch,
)
from fugue.core.work.config import WorkConfig
from fugue.core.work.result import WorkResult
from fugue.core.work.route import Route, Tier
from fugue.core.work.run.state import RunState
from fugue.errors import FlowError, FlowStopped, FugueError, GitHubError

Deps = FlowDeps[WorkConfig]
Context = GraphRunContext[RunState, Deps]


class RunStep(Step[RunState, Deps, WorkResult]):
    """A step in the run of an M."""


class BatchStep(RunStep):
    """Report which units were being worked when a batch step failed."""

    async def execute(self, ctx: Context) -> None:
        try:
            await super().execute(ctx)
        except FlowStopped:
            raise
        except FugueError as error:
            batch = ctx.state.batch
            assert batch is not None
            units = ", ".join(f"#{unit.ticket.number}" for unit in batch.units)
            raise FlowError(
                f"{self.name} ({units}): {str(error) or type(error).__name__}"
            ) from error


@dataclass
class ReadTicketNode(RunStep):
    name = "Check the M"

    @classmethod
    def parts(cls, config: WorkConfig) -> tuple[str, ...]:
        return ReadTicket.PARTS

    async def act(self, state: RunState, deps: Deps) -> str:
        github, config = deps.github, deps.config
        ticket = await ReadTicket(github, deps.reporter).perform(state.number)
        state.ticket = ticket
        tier = Route.TIERS.get(ticket.issue_type)
        if tier is Tier.UNIT:
            parent = await github.issue.parent(ticket.number)
            if parent is not None and Route.is_logic(parent.issue_type):
                raise FlowError(
                    f"#{ticket.number} is a unit of {parent.issue_type} #{parent.number}: "
                    f"run #{parent.number} with `fugue run {parent.number}`"
                )
        if tier is not Tier.LOGIC:
            raise FlowError(
                f"#{ticket.number} is a {ticket.issue_type or 'ticket with no issue type'}: "
                "`fugue run` runs a Feature, Bug or Maintenance that has units"
            )
        if not await github.issue.sub_issues(ticket.number, limit=None):
            raise FlowError(
                f"#{ticket.number} has no units: run `fugue work {ticket.number}` first"
            )
        if github.config.project is None:
            raise FlowError(
                f"No project is set, so the status of #{ticket.number}'s units cannot be checked. "
                "Set one with --project, GITHUB_PROJECT, or `fugue config set github.project N`."
            )
        try:
            item = await github.project.item(ticket.number, columns=(config.status_field,))
        except (GitHubError, RequestError) as error:
            reason = str(error) or type(error).__name__
            raise FlowError(f"Cannot read the status of #{ticket.number}: {reason}") from error

        status = next(
            (
                value
                for field, value in item.fields.items()
                if field.casefold() == config.status_field.casefold()
            ),
            None,
        )
        if not status or not status.strip():
            raise FlowError(f"Cannot read the status of #{ticket.number}: no status")
        if status not in (config.ready_status, config.started_status):
            raise FlowError(
                f"#{ticket.number} is {status}: only an M that is {config.ready_status} "
                f"or {config.started_status} can be run"
            )
        return f"#{ticket.number} {ticket.title}"

    async def run(self, ctx: Context) -> LockBranchNode:
        await self.execute(ctx)
        return LockBranchNode()


@dataclass
class LockBranchNode(RunStep):
    name = "Lock the branch"

    async def act(self, state: RunState, deps: Deps) -> str:
        branch = Naming(deps.config.slug_length).branch(state.read_ticket)
        state.lock = await LockBranch(deps.github, deps.reporter).perform(
            branch, run_id=deps.run_id
        )
        return branch

    async def run(self, ctx: Context) -> PickBatchNode:
        await self.execute(ctx)
        return PickBatchNode()


@dataclass
class PickBatchNode(RunStep):
    name = "Pick the next batch"

    @classmethod
    def parts(cls, config: WorkConfig) -> tuple[str, ...]:
        return PickBatch.PARTS

    async def act(self, state: RunState, deps: Deps) -> str:
        config, reporter = deps.config, deps.reporter
        batch = await PickBatch(deps.github, reporter).perform(
            state.read_ticket,
            field=config.status_field,
            done=config.done_status,
            continuing=(config.started_status, config.review_status),
            batch_size=config.batch_size,
        )
        state.batch = batch
        if batch.finished and not state.picked:
            await reporter.report(
                Message(text=f"Nothing to run: every unit of #{state.number} is done")
            )
        elif not batch.units:
            if batch.done:
                done = ", ".join(f"#{ticket.number}" for ticket in batch.done)
                await reporter.report(Message(text=f"Done: {done}"))
            for unit in batch.blocked:
                blockers = ", ".join(unit.blockers)
                await reporter.report(
                    Message(text=f"#{unit.ticket.number} is left, blocked by {blockers}")
                )
        else:
            continued = [unit for unit in batch.units if unit.continued]
            if continued:
                listing = ", ".join(f"#{unit.ticket.number} is {unit.status}" for unit in continued)
                answer = await reporter.ask(Ask(text=f"{listing}. Continue them?", default="no"))
                if answer.value != "yes":
                    numbers = ", ".join(f"#{unit.ticket.number}" for unit in continued)
                    raise FlowStopped(f"{numbers} were not continued.")
        return ", ".join(f"#{unit.ticket.number}" for unit in batch.units)

    async def run(self, ctx: Context) -> PrepareBranchNode | PlanBatchNode | End[WorkResult]:
        await self.execute(ctx)
        state = ctx.state
        assert state.batch is not None
        if not state.batch.units:
            return End(
                WorkResult(
                    repository=ctx.deps.github.slug,
                    ticket=state.read_ticket,
                    worktree=state.worktree,
                    pull=state.pull,
                )
            )
        if state.worktree is None:
            return PrepareBranchNode()
        return PlanBatchNode()


@dataclass
class PrepareBranchNode(BatchStep):
    name = "Prepare the branch"

    async def act(self, state: RunState, deps: Deps) -> str:
        config = deps.config
        assert state.batch is not None
        state.worktree = await PrepareBranch(deps.github, deps.reporter).perform(
            state.read_ticket,
            base=config.base_branch,
            root=config.worktree_root,
            slug_length=config.slug_length,
            ahead=any(unit.continued for unit in state.batch.units),
        )
        state.pull = await deps.github.pr.for_branch(state.worktree.branch)
        return state.worktree.branch

    async def run(self, ctx: Context) -> PlanBatchNode:
        await self.execute(ctx)
        return PlanBatchNode()


@dataclass
class PlanBatchNode(BatchStep):
    name = "Plan the batch"

    async def act(self, state: RunState, deps: Deps) -> str:
        config = deps.config
        batch, worktree = state.batch, state.worktree
        assert batch is not None and worktree is not None
        commits = Commits(worktree.path)
        if state.picked:
            published = await commits.head()
        else:
            published = await commits.published(worktree.branch, worktree.base)
        numbers = {unit.ticket.number for unit in batch.units}
        stray = []
        for commit in await commits.since(published):
            tag = UNIT_TAG.match(commit.subject)
            if tag is None or int(tag[1]) not in numbers:
                stray.append(f"{commit.sha[:7]} `{commit.subject}`")
        if stray:
            raise FlowError(
                f"{worktree.branch} has commits that are not pushed and are not of this batch's "
                f"units: {', '.join(stray)}. Push or sort them out in {worktree.path}, "
                "then run again"
            )
        starts = {published: len(await commits.since(published))}
        for unit in batch.units:
            if unit.continued:
                start, _ = await commits.unit_range(worktree.base, unit.ticket.number)
                if start not in starts:
                    starts[start] = len(await commits.since(start))
        state.base_head = max(starts, key=starts.__getitem__)

        await PlanBatch(deps.github, deps.reporter).perform(
            batch,
            agents=state.agents,
            parent=state.read_ticket,
            worktree=worktree,
            field=config.status_field,
            analysis_status=config.analysis_status,
            ready_status=config.ready_status,
        )
        await StartParent(deps.github, deps.reporter).perform(
            state.read_ticket,
            field=config.status_field,
            ready=config.ready_status,
            started=config.started_status,
            strict=True,
        )
        return ""

    async def run(self, ctx: Context) -> BuildBatchNode:
        await self.execute(ctx)
        return BuildBatchNode()


@dataclass
class BuildBatchNode(BatchStep):
    name = "Build the batch and check its commits"

    async def act(self, state: RunState, deps: Deps) -> str:
        assert state.batch is not None and state.worktree is not None
        await BuildBatch(deps.github, deps.reporter).perform(
            state.batch,
            agents=state.agents,
            parent=state.read_ticket,
            worktree=state.worktree,
            pull=state.pull,
            base_head=state.base_head,
            field=deps.config.status_field,
            started_status=deps.config.started_status,
        )
        return ""

    async def run(self, ctx: Context) -> PushBatchNode:
        await self.execute(ctx)
        return PushBatchNode()


@dataclass
class PushBatchNode(BatchStep):
    name = "Push the batch"

    async def act(self, state: RunState, deps: Deps) -> str:
        assert state.batch is not None and state.worktree is not None
        state.pull = await PushBatch(deps.github, deps.reporter).perform(
            state.batch, parent=state.read_ticket, worktree=state.worktree
        )
        return f"#{state.pull.number}"

    async def run(self, ctx: Context) -> ReviewBatchNode:
        await self.execute(ctx)
        return ReviewBatchNode()


@dataclass
class ReviewBatchNode(BatchStep):
    name = "Review the batch"

    async def act(self, state: RunState, deps: Deps) -> str:
        config = deps.config
        batch, worktree, pull = state.batch, state.worktree, state.pull
        assert batch is not None and worktree is not None and pull is not None
        review = await ReviewBatch(deps.github, deps.reporter).perform(
            batch,
            agents=state.agents,
            parent=state.read_ticket,
            pull=pull,
            worktree=worktree,
            base_head=state.base_head,
            field=config.status_field,
            review_status=config.review_status,
        )
        state.checks = None
        if review.blocking:
            move = MoveStatus(deps.github, deps.reporter)
            for unit in batch.units:
                await move.perform(
                    unit.ticket.number, field=config.status_field, to=config.started_status
                )
            state.review = review
            return f"{len(review.blocking)} blocking finding(s)"
        state.review = None
        if review.non_blocking:
            await deps.reporter.report(
                Message(
                    text=f"{len(review.non_blocking)} non-blocking findings to file later "
                    "(filing them is not built yet):\n"
                    + "\n".join(f"- {finding}" for finding in review.non_blocking),
                    level="warning",
                )
            )
        return "no blocking findings"

    async def run(self, ctx: Context) -> FinishBatchNode | FixBatchNode:
        await self.execute(ctx)
        return FixBatchNode() if ctx.state.review is not None else FinishBatchNode()


@dataclass
class FinishBatchNode(BatchStep):
    name = "Wait for the checks"

    async def act(self, state: RunState, deps: Deps) -> str:
        config = deps.config
        assert state.batch is not None and state.worktree is not None and state.pull is not None
        result = await FinishBatch(deps.github, deps.reporter).perform(
            state.batch,
            pull=state.pull,
            worktree=state.worktree,
            field=config.status_field,
            done_status=config.done_status,
            timeout=config.ci_timeout,
            interval=config.ci_interval,
            grace=config.ci_grace,
        )
        state.review = None
        if result.waited and not result.passed:
            state.checks = result
            return "checks failed"
        state.checks = None
        state.picked = True
        return "batch done"

    async def run(self, ctx: Context) -> PickBatchNode | FixBatchNode:
        await self.execute(ctx)
        return FixBatchNode() if ctx.state.checks is not None else PickBatchNode()


@dataclass
class FixBatchNode(BatchStep):
    name = "Fix the batch"
    checkpoint = False

    async def act(self, state: RunState, deps: Deps) -> str:
        assert state.batch is not None and state.worktree is not None and state.pull is not None
        await FixBatch(deps.github, deps.reporter).perform(
            state.batch,
            agents=state.agents,
            parent=state.read_ticket,
            worktree=state.worktree,
            pull=state.pull,
            base_head=state.base_head,
            field=deps.config.status_field,
            started_status=deps.config.started_status,
            review=state.review,
            checks=state.checks,
        )
        return ""

    async def run(self, ctx: Context) -> PushBatchNode:
        await self.execute(ctx)
        return PushBatchNode()
