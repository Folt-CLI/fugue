"""Check an open pull request and wait for the checks on its head."""

import asyncio
from dataclasses import dataclass

from fugue.core.decisions import PullRequestReadinessInput, evaluate_pr_readiness
from fugue.core.flow.actions.action import Action
from fugue.core.flow.actions.wait_for_checks import WaitForChecks
from fugue.errors import FlowError
from fugue.models import ChecksResult, PullRequest


@dataclass(frozen=True)
class ReadyToMerge:
    sha: str
    checks: ChecksResult
    conflict: bool = False


class CheckReadyToMerge(Action):
    PARTS = ("Read the pull request from GitHub", "Wait for the checks")
    MERGEABLE_REREADS = 3
    MERGEABLE_PAUSE = 2.0

    async def perform(
        self,
        pull: PullRequest,
        *,
        base: str | None,
        timeout: float,
        interval: float,
        grace: float,
        pushed: str | None = None,
    ) -> ReadyToMerge:
        number = pull.number
        async with self.part(self.PARTS[0]):
            target = base or await self.github.branch.default()
            current = await self._read(number, target, pushed)
            if pushed is None and current.mergeable is False:
                return ReadyToMerge(
                    sha=current.sha, checks=ChecksResult(waited=False), conflict=True
                )

        async with self.part(self.PARTS[1]):
            checks = await WaitForChecks(self.github, self.reporter).perform(
                number, current.sha, timeout=timeout, interval=interval, grace=grace
            )
            assessment = evaluate_pr_readiness(
                PullRequestReadinessInput(
                    pr_number=number,
                    state=current.state,
                    draft=current.draft,
                    base_branch=current.base,
                    expected_base_branch=target,
                    head_sha=current.sha,
                    mergeable=None,
                    failed_checks=tuple(check.name for check in checks.failed),
                )
            )
            if not assessment.ready:
                raise FlowError(assessment.reasons[0])
        if pushed is not None:
            async with self.part(self.PARTS[0]):
                current = await self._read(number, target, pushed)
        return ReadyToMerge(sha=current.sha, checks=checks, conflict=current.mergeable is False)

    async def _read(self, number: int, target: str, pushed: str | None) -> PullRequest:
        for read in range(self.MERGEABLE_REREADS + 1):
            if read:
                await asyncio.sleep(self.MERGEABLE_PAUSE)
            current = await self.github.pr.get(number)
            assessment = evaluate_pr_readiness(
                PullRequestReadinessInput(
                    pr_number=number,
                    state=current.state,
                    draft=current.draft,
                    base_branch=current.base,
                    expected_base_branch=target,
                    head_sha=current.sha,
                    mergeable=None,
                )
            )
            if not assessment.ready:
                raise FlowError(assessment.reasons[0])
            if pushed is not None and current.sha != pushed:
                raise FlowError(
                    f"GitHub still shows head {current.sha[:7]} after pushing {pushed[:7]}"
                )
            if current.mergeable is not None:
                break
        return current
