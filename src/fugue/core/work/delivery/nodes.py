"""The steps of a delivery run."""

from __future__ import annotations

from dataclasses import dataclass
from shlex import quote

from githubkit.exception import RequestError
from pydantic_graph import End, GraphRunContext

from fugue.core.flow import (
    ApproveMerge,
    CheckClosable,
    CheckReadyToMerge,
    CheckUnitDone,
    CheckUnitsDone,
    CloseDelivered,
    DecideDelivery,
    DeliveryKind,
    FlowDeps,
    LockBranch,
    MergeApprovedHead,
    MergeBase,
    Naming,
    ReadContext,
    ReadParentTickets,
    ReadTicket,
    Step,
    UnitsCheck,
    WaitForChecks,
)
from fugue.core.gitops import Commits
from fugue.core.reporting import Message, PullRequestReady
from fugue.core.work.config import WorkConfig
from fugue.core.work.delivery.answers import AnswerSource, SettledDecision, decision_key
from fugue.core.work.delivery.record import SettlementRecord
from fugue.core.work.delivery.resolution import CONTEXT_STOP_CHOICE, Outcome, Resolution
from fugue.core.work.delivery.resolver_input import ResolverInput
from fugue.core.work.delivery.review import MergeReviewInput
from fugue.core.work.delivery.state import DeliveryState
from fugue.core.work.result import WorkResult
from fugue.core.work.unit.decision_question import ask_decision
from fugue.core.work.unit.nodes import DecisionNode
from fugue.errors import FlowError, FlowStopped, GitHubError

Deps = FlowDeps[WorkConfig]
Context = GraphRunContext[DeliveryState, Deps]
MAX_FIX_ROUNDS = 2
MAX_RESOLUTIONS = 2


async def _check_done(state: DeliveryState, deps: Deps) -> UnitsCheck | None:
    config = deps.config
    ticket = state.read_ticket
    if state.kind is DeliveryKind.M:
        return await CheckUnitsDone(deps.github, deps.reporter).perform(
            ticket, field=config.status_field, done=config.done_status
        )
    await CheckUnitDone(deps.github, deps.reporter).perform(
        ticket, field=config.status_field, done=config.done_status
    )
    return None


class DeliveryStep(Step[DeliveryState, Deps, WorkResult]):
    """A step that adapts a delivery action to the run's state."""


@dataclass
class ReadTicketNode(DeliveryStep):
    name = "Decide what to deliver"

    @classmethod
    def parts(cls, config: WorkConfig) -> tuple[str, ...]:
        return ReadTicket.PARTS + DecideDelivery.PARTS

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        state.ticket = await ReadTicket(deps.github, deps.reporter).perform(
            state.number, allow_closed=True
        )
        state.kind = await DecideDelivery(deps.github, deps.reporter).perform(state.ticket)
        return "M" if state.kind is DeliveryKind.M else "standalone unit"

    async def run(self, ctx: Context) -> LockBranchNode:
        await self.execute(ctx)
        return LockBranchNode()


@dataclass
class LockBranchNode(DeliveryStep):
    name = "Lock the branch"

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        branch = Naming(deps.config.slug_length).branch(state.read_ticket)
        state.lock = await LockBranch(deps.github, deps.reporter).perform(
            branch, run_id=deps.run_id
        )
        return branch

    async def run(self, ctx: Context) -> FindPullRequestNode:
        await self.execute(ctx)
        return FindPullRequestNode()


@dataclass
class FindPullRequestNode(DeliveryStep):
    name = "Find the pull request"

    @classmethod
    def parts(cls, config: WorkConfig) -> tuple[str, ...]:
        return ("Find the pull request on GitHub",)

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        naming = Naming(deps.config.slug_length)
        ticket = state.read_ticket
        async with self.part(deps, self.parts(deps.config)[0]):
            state.pull = await deps.github.pr.for_delivery(naming.prefix(ticket))
        if state.pull.head != naming.branch(ticket):
            state.pull_lock = await LockBranch(deps.github, deps.reporter).perform(
                state.pull.head, run_id=deps.run_id
            )
        await deps.reporter.report(PullRequestReady(pull=state.pull))
        return f"#{state.pull.number}"

    async def run(self, ctx: Context) -> CheckDoneNode:
        await self.execute(ctx)
        return CheckDoneNode()


@dataclass
class CheckDoneNode(DeliveryStep):
    name = "Check the work is Done"

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        config = deps.config
        state.units = await _check_done(state, deps)
        if state.units is not None:
            state.closing = [(unit, config.unit_disposition) for unit in state.units.counted]
        state.closing.append((state.read_ticket, config.parent_disposition))
        return config.done_status

    async def run(self, ctx: Context) -> CheckClosableNode:
        await self.execute(ctx)
        return CheckClosableNode()


@dataclass
class CheckClosableNode(DeliveryStep):
    name = "Check that the tickets can close"

    @classmethod
    def parts(cls, config: WorkConfig) -> tuple[str, ...]:
        return CheckClosable.PARTS

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        config = deps.config
        await CheckClosable(deps.github, deps.reporter).perform(
            state.closing,
            disposition_field=config.disposition_field,
            status_field=config.status_field,
            done=config.done_status,
        )
        return ""

    async def run(self, ctx: Context) -> CheckReadyToMergeNode | CloseDeliveredNode:
        await self.execute(ctx)
        assert ctx.state.pull is not None
        if ctx.state.pull.state == "merged":
            return CloseDeliveredNode()
        return CheckReadyToMergeNode()


@dataclass
class CheckReadyToMergeNode(DeliveryStep):
    name = "Check that the pull request is ready"

    @classmethod
    def parts(cls, config: WorkConfig) -> tuple[str, ...]:
        return CheckReadyToMerge.PARTS

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        config = deps.config
        assert state.pull is not None
        base = config.base_branch or await deps.github.branch.default()
        state.ready = await CheckReadyToMerge(deps.github, deps.reporter).perform(
            state.pull,
            base=base,
            timeout=config.ci_timeout,
            interval=config.ci_interval,
            grace=config.ci_grace,
        )
        if state.pushed is not None and state.ready.sha != state.pushed:
            raise FlowError(
                f"GitHub still shows head {state.ready.sha[:7]} after pushing {state.pushed[:7]}"
            )
        if state.pushed is not None and state.ready.conflict:
            async with self.part(deps, self.parts(config)[1]):
                checks = await WaitForChecks(deps.github, deps.reporter).perform(
                    state.pull.number,
                    state.pushed,
                    timeout=config.ci_timeout,
                    interval=config.ci_interval,
                    grace=config.ci_grace,
                )
                if checks.failed:
                    names = ", ".join(check.name for check in checks.failed)
                    raise FlowError(f"Pull request #{state.pull.number} has failed checks: {names}")
        state.pull = state.pull.model_copy(update={"base": base})
        return state.ready.sha

    async def run(self, ctx: Context) -> ApproveMergeNode | MergeBaseNode:
        await self.execute(ctx)
        assert ctx.state.ready is not None
        if ctx.state.ready.conflict:
            return MergeBaseNode()
        return ApproveMergeNode()


@dataclass
class MergeBaseNode(DeliveryStep):
    name = "Merge the base branch"

    @classmethod
    def parts(cls, config: WorkConfig) -> tuple[str, ...]:
        return MergeBase.PARTS

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        assert state.pull is not None
        if state.resolutions >= MAX_RESOLUTIONS:
            raise FlowError(
                f"Pull request #{state.pull.number} still has conflicts after "
                f"{MAX_RESOLUTIONS} resolutions"
            )
        result = await MergeBase(deps.github, deps.reporter).perform(
            state.read_ticket,
            state.pull,
            base=state.pull.base,
            root=deps.config.worktree_root,
            slug_length=deps.config.slug_length,
        )
        if result.resumed is not None and result.resumed == state.pushed:
            raise FlowError(
                f"GitHub still reports conflicts for pull request #{state.pull.number} "
                f"at {result.resumed[:7]}, but the base has not moved"
            )
        state.worktree = result.worktree
        state.conflicted = result.conflicted
        state.context_fetched = False
        state.context = None
        state.parents = None
        state.settled.clear()
        state.looked_up.clear()
        state.merge_commit = None
        state.resolution = None
        state.findings = ()
        state.review_files = ()
        state.recorded_answers = 0
        if result.resumed is None:
            state.resolutions += 1
        else:
            message = await Commits(result.worktree.path).message(result.resumed)
            record = SettlementRecord.parse(message)
            if record is None:
                raise FlowError(
                    f"The merge commit {result.resumed[:7]} has no settlement record to resume from"
                )
            state.merge_commit = result.resumed
            state.conflicted = tuple(path for path, _ in record.files)
            state.settled.extend(
                SettledDecision(
                    question=decision.question,
                    source=decision.source,
                    answer=decision.settled,
                    ticket=decision.ticket,
                    quote=decision.quote,
                )
                for decision in record.decisions
            )
            state.recorded_answers = len(state.settled)
        return result.worktree.branch

    async def run(self, ctx: Context) -> ReviewMergeNode | ResolveConflictsNode:
        await self.execute(ctx)
        if ctx.state.merge_commit is not None:
            return ReviewMergeNode()
        return ResolveConflictsNode()


@dataclass
class ResolveConflictsNode(DeliveryStep):
    name = "Resolve the conflicts"

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        worktree = state.worktree
        assert worktree is not None and state.resolver is not None
        state.resolver_runs += 1
        commits = Commits(worktree.path)
        resolver_input = await ResolverInput.gather(
            commits,
            worktree.base,
            state.review_files or state.conflicted,
            context=state.context,
            answers=tuple(state.settled),
            findings=state.findings,
            merge=state.merge_commit,
        )
        before = await commits.head()
        try:
            state.resolution = await state.resolver.run(
                worktree, resolver_input.render(), state.resolver_runs, deps.reporter
            )
        finally:
            if await commits.head() != before:
                raise FlowError(f"The resolver changed the worktree head in {worktree.path}")
        if state.resolution.outcome is Outcome.FAILED:
            raise FlowError(
                "The resolver must give one outcome and name any tickets it needs for context"
            )
        return state.resolution.outcome.value

    async def run(self, ctx: Context) -> FetchContextNode | AnswerDecisionNode | CommitMergeNode:
        await self.execute(ctx)
        state = ctx.state
        resolution = state.resolution
        assert resolution is not None
        if resolution.outcome is Outcome.NEEDS_CONTEXT:
            if not state.context_fetched:
                return FetchContextNode()
            resolution = state.resolution = Resolution(
                outcome=Outcome.NEEDS_DECISION, decision=resolution.as_decision()
            )
        if resolution.outcome is Outcome.NEEDS_DECISION:
            return AnswerDecisionNode()
        return CommitMergeNode()


@dataclass
class FetchContextNode(DeliveryStep):
    name = "Fetch the tickets for the resolver"

    @classmethod
    def parts(cls, config: WorkConfig) -> tuple[str, ...]:
        return ReadContext.PARTS

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        assert state.resolution is not None
        tickets = state.resolution.tickets
        state.context = await ReadContext(deps.github, deps.reporter).perform(tickets)
        state.context_fetched = True
        return ", ".join(f"#{number}" for number in tickets)

    async def run(self, ctx: Context) -> ResolveConflictsNode:
        await self.execute(ctx)
        return ResolveConflictsNode()


@dataclass
class AnswerDecisionNode(DeliveryStep):
    name = "Answer the resolver's decision"
    checkpoint = False

    @classmethod
    def parts(cls, config: WorkConfig) -> tuple[str, ...]:
        return ReadParentTickets.PARTS

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        assert state.resolution is not None and state.resolution.decision is not None
        decision = state.resolution.decision
        question = decision.question or decision.body
        key = decision_key(question)
        stop_message = f"Stopped: the decision on #{state.number} stays pending."
        if key not in state.looked_up:
            state.looked_up.add(key)
            if state.parents is None:
                state.parents = await ReadParentTickets(deps.github, deps.reporter).perform(
                    state.read_ticket
                )
            if state.parents.texts:
                assert state.lookup is not None
                state.lookups += 1
                found = await state.lookup.run(
                    decision, state.parents, state.lookups, deps.reporter
                )
                if found is not None:
                    if (found.choice or found.answer) in ("Stop", CONTEXT_STOP_CHOICE):
                        raise FlowStopped(stop_message)
                    state.settled.append(
                        SettledDecision(
                            question=question,
                            source=AnswerSource.TICKET,
                            answer=found.answer,
                            choice=found.choice,
                            ticket=found.ticket,
                            quote=found.quote,
                            recommended=decision.recommended,
                        )
                    )
                    return f"answered by ticket #{found.ticket}"

        if deps.config.headless or not deps.reporter.can_converse:
            assert state.worktree is not None
            if state.merge_commit is None:
                abort = f"git -C {quote(str(state.worktree.path))} merge --abort"
                recovery = (
                    "The local merge is still in progress. "
                    "Save any worktree edits you want to keep, "
                    f"then run `{abort}` to restart the resolution. "
                    "Move aside any remaining uncommitted changes before retrying."
                )
            else:
                recovery = (
                    "The merge commit is local and not pushed. "
                    f"Run `fugue merge {state.number}` in an interactive terminal "
                    "to resume at the review."
                )
            printed = DecisionNode.printed(
                state.number, decision, f"fugue merge {state.number}", recovery=recovery
            )
            await deps.reporter.report(Message(text=printed))
            raise FlowStopped(f"Stopped: #{state.number} waits for the developer's decision.")
        answer, _ = await ask_decision(
            deps.reporter,
            decision,
            stop_message,
            additional_stop_choice=CONTEXT_STOP_CHOICE,
        )
        state.settled.append(
            SettledDecision(
                question=question,
                source=AnswerSource.DEVELOPER,
                answer=answer,
                recommended=decision.recommended,
            )
        )
        return "answered by the developer"

    async def run(self, ctx: Context) -> ResolveConflictsNode:
        await self.execute(ctx)
        return ResolveConflictsNode()


@dataclass
class CommitMergeNode(DeliveryStep):
    name = "Commit the merge"

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        worktree = state.worktree
        assert worktree is not None and state.resolution is not None
        ticket = state.read_ticket
        skipped = state.parents.skipped if state.parents is not None else ()
        commits = Commits(worktree.path)
        previous = None
        if state.merge_commit is None:
            history = await SettlementRecord.unpublished(
                commits, await commits.head(), worktree.branch, include_head=True
            )
            for _, carried in history:
                previous = carried if previous is None else previous.followed_by(carried)
        else:
            previous = SettlementRecord.parse(await commits.message(state.merge_commit))
            if previous is None:
                raise FlowError(
                    f"The merge commit {state.merge_commit[:7]} has no readable settlement record"
                )
        record = SettlementRecord.build(
            state.review_files or state.conflicted,
            state.resolution.notes,
            state.settled[state.recorded_answers :],
            skipped,
            previous=previous,
        )
        message = (
            f"{ticket.issue_type}[#{ticket.number}]: "
            f"Merge {worktree.base} into {worktree.branch}\n\n"
            f"Summary: Merge {worktree.base} and settle conflicts.\n\n"
            f"{record.render()}"
        )
        if state.merge_commit is None:
            state.merge_commit = await commits.commit_merge(message, state.conflicted)
        else:
            state.merge_commit = await commits.amend_merge(message, state.review_files)
        state.recorded_answers = len(state.settled)
        return state.merge_commit

    async def run(self, ctx: Context) -> ReviewMergeNode:
        await self.execute(ctx)
        return ReviewMergeNode()


@dataclass
class ReviewMergeNode(DeliveryStep):
    name = "Review the resolution"

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        worktree = state.worktree
        assert worktree is not None and state.merge_commit is not None
        assert state.reviewer is not None
        state.reviews += 1
        review_input = await MergeReviewInput.gather(
            Commits(worktree.path),
            state.merge_commit,
            state.conflicted,
            state.settled,
            branch=worktree.branch,
        )
        state.review_files = review_input.files
        state.review = await state.reviewer.run(
            worktree, review_input.render(), state.reviews, deps.reporter
        )
        return f"Blocking findings: {len(state.review.blocking)}"

    async def run(self, ctx: Context) -> AnswerDecisionNode | ResolveConflictsNode | PushMergeNode:
        await self.execute(ctx)
        state = ctx.state
        review = state.review
        assert review is not None
        if review.blocking:
            if state.fix_rounds == MAX_FIX_ROUNDS:
                findings = "\n".join(f"- {finding}" for finding in review.blocking)
                raise FlowError(f"The resolution still has blocking findings:\n{findings}")
            state.fix_rounds += 1
            state.findings = review.blocking
        if review.decision is not None:
            state.resolution = Resolution(outcome=Outcome.NEEDS_DECISION, decision=review.decision)
            return AnswerDecisionNode()
        if review.blocking:
            return ResolveConflictsNode()
        state.findings = ()
        return PushMergeNode()


@dataclass
class PushMergeNode(DeliveryStep):
    name = "Push the resolution"

    @classmethod
    def parts(cls, config: WorkConfig) -> tuple[str, ...]:
        return ("Push the merge commit",)

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        assert state.worktree is not None and state.pull is not None
        assert state.merge_commit is not None
        token = deps.github.config.token.get_secret_value()
        commits = Commits(state.worktree.path, token)
        async with self.part(deps, self.parts(deps.config)[0]):
            if await commits.head() != state.merge_commit:
                raise FlowError("The worktree head changed after the resolution was reviewed")
            await commits.push(state.pull.head)
        state.pushed = state.merge_commit
        return state.pushed

    async def run(self, ctx: Context) -> CheckReadyToMergeNode:
        await self.execute(ctx)
        return CheckReadyToMergeNode()


@dataclass
class ApproveMergeNode(DeliveryStep):
    name = "Ask for merge approval"
    checkpoint = False

    @classmethod
    def parts(cls, config: WorkConfig) -> tuple[str, ...]:
        return ApproveMerge.PARTS

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        assert state.pull is not None and state.ready is not None
        async with self.part(deps, ApproveMerge.PARTS[0]):
            message = await deps.github.pr.commit_message(state.ready.sha)
        resolution: list[str] = []
        if message is not None:
            record = SettlementRecord.parse(message)
            if record is not None:
                resolution = record.approval_lines()
            elif SettlementRecord.HEADING in message.splitlines():
                resolution = ["The merge commit has a settlement record that Fugue could not read."]
        state.approved_sha = await ApproveMerge(deps.github, deps.reporter).perform(
            state.pull,
            state.ready,
            state.closing,
            left_out=state.units.left_out if state.units is not None else (),
            disposition_field=deps.config.disposition_field,
            resolution=resolution,
        )
        return state.approved_sha

    async def run(self, ctx: Context) -> MergeApprovedHeadNode:
        await self.execute(ctx)
        return MergeApprovedHeadNode()


@dataclass
class MergeApprovedHeadNode(DeliveryStep):
    name = "Merge the pull request"

    @classmethod
    def parts(cls, config: WorkConfig) -> tuple[str, ...]:
        return MergeApprovedHead.PARTS

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        config = deps.config
        assert state.pull is not None and state.approved_sha is not None
        assert state.kind is not None
        state.pull = await MergeApprovedHead(deps.github, deps.reporter).perform(
            state.pull,
            state.approved_sha,
            state.read_ticket,
            kind=state.kind,
            units=state.units,
            base=config.base_branch,
            field=config.status_field,
            done=config.done_status,
        )
        return f"#{state.pull.number}"

    async def run(self, ctx: Context) -> CloseDeliveredNode:
        await self.execute(ctx)
        return CloseDeliveredNode()


@dataclass
class CloseDeliveredNode(DeliveryStep):
    name = "Close the delivered tickets"

    @classmethod
    def parts(cls, config: WorkConfig) -> tuple[str, ...]:
        return CheckUnitsDone.PARTS + CheckUnitDone.PARTS + CloseDelivered.PARTS

    async def act(self, state: DeliveryState, deps: Deps) -> str:
        config = deps.config
        assert state.pull is not None and state.kind is not None
        current_units = await _check_done(state, deps)
        if current_units is not None:
            assert state.units is not None
            if {unit.url for unit in current_units.counted} != {
                unit.url for unit in state.units.counted
            }:
                raise FlowError(f"The counted units of #{state.number} changed before closing")
        updated = await CloseDelivered(deps.github, deps.reporter).perform(
            state.pull,
            state.read_ticket,
            kind=state.kind,
            units=state.units,
            base=config.base_branch,
            disposition_field=config.disposition_field,
            unit_disposition=config.unit_disposition,
            parent_disposition=config.parent_disposition,
            status_field=config.status_field,
            done=config.done_status,
        )
        if not updated and await self._already_delivered(state, deps):
            await deps.reporter.report(Message(text=f"#{state.number} is already delivered"))
            return "already delivered"
        return ""

    async def _already_delivered(self, state: DeliveryState, deps: Deps) -> bool:
        field = deps.config.disposition_field
        for ticket, disposition in state.closing:
            try:
                current = await deps.github.issue.get(ticket.number)
                is_m = state.kind is DeliveryKind.M and ticket.number == state.number
                if current.state != "closed" or (
                    current.state_reason == "not_planned" and not is_m
                ):
                    return False

                item = await deps.github.project.item(ticket.number, columns=(field,))
            except (GitHubError, RequestError) as error:
                reason = str(error) or type(error).__name__
                raise FlowError(
                    f"Delivery completion could not be verified for #{ticket.number}: {reason}"
                ) from error
            fields = {key.casefold(): value for key, value in item.fields.items()}
            if fields.get(field.casefold(), "").casefold() != disposition.casefold():
                return False
        return True

    async def run(self, ctx: Context) -> End[WorkResult]:
        await self.execute(ctx)
        return End(
            WorkResult(
                repository=ctx.deps.github.slug,
                ticket=ctx.state.read_ticket,
                pull=ctx.state.pull,
            )
        )
