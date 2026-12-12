"""The delivery flow for an open or merged pull request."""

from fugue.core.flow import Flow, StepOutline
from fugue.core.github import Github
from fugue.core.reporting import Reporter
from fugue.core.work.config import WorkConfig
from fugue.core.work.delivery.lookup import Lookup, SdkLookup
from fugue.core.work.delivery.nodes import (
    AnswerDecisionNode,
    ApproveMergeNode,
    CheckClosableNode,
    CheckDoneNode,
    CheckReadyToMergeNode,
    CloseDeliveredNode,
    CommitMergeNode,
    FetchContextNode,
    FindPullRequestNode,
    LockBranchNode,
    MergeApprovedHeadNode,
    MergeBaseNode,
    PushMergeNode,
    ReadTicketNode,
    ResolveConflictsNode,
    ReviewMergeNode,
)
from fugue.core.work.delivery.resolver import Resolver, SdkResolver
from fugue.core.work.delivery.review import MergeReviewer, SdkMergeReviewer
from fugue.core.work.delivery.state import DeliveryState
from fugue.core.work.result import WorkResult


class DeliveryFlow(Flow[WorkConfig, DeliveryState, WorkResult]):
    """Deliver an M or a standalone unit through its pull request."""

    name = "delivery"
    config_type = WorkConfig
    state_type = DeliveryState
    result_type = WorkResult
    start = ReadTicketNode

    def __init__(
        self,
        github: Github | None = None,
        config: WorkConfig | None = None,
        resolver: Resolver | None = None,
        lookup: Lookup | None = None,
        reviewer: MergeReviewer | None = None,
    ) -> None:
        super().__init__(github, config)
        self.resolver = resolver or SdkResolver.default()
        self.lookup = lookup or SdkLookup.default()
        self.reviewer = reviewer or SdkMergeReviewer.default()

    def steps(self) -> list[StepOutline]:
        """List the checklist in the order used for an open pull request."""
        nodes = (
            ReadTicketNode,
            LockBranchNode,
            FindPullRequestNode,
            CheckDoneNode,
            CheckClosableNode,
            CheckReadyToMergeNode,
            MergeBaseNode,
            ResolveConflictsNode,
            FetchContextNode,
            AnswerDecisionNode,
            CommitMergeNode,
            ReviewMergeNode,
            PushMergeNode,
            ApproveMergeNode,
            MergeApprovedHeadNode,
            CloseDeliveredNode,
        )
        return [StepOutline(node.name, node.parts(self.config)) for node in nodes]

    async def run(self, number: int, reporter: Reporter) -> WorkResult:
        state = DeliveryState(
            number=number, resolver=self.resolver, lookup=self.lookup, reviewer=self.reviewer
        )
        try:
            return await self.execute(state, reporter, f"#{number}")
        finally:
            try:
                if state.pull_lock is not None:
                    state.pull_lock.release()
            finally:
                if state.lock is not None:
                    state.lock.release()
