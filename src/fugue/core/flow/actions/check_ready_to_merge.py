"""Check an open pull request and wait for the checks on its head."""

import asyncio
from dataclasses import dataclass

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
    ) -> ReadyToMerge:
        number = pull.number
        reference = f"Pull request #{number}"
        async with self.part(self.PARTS[0]):
            target = base or await self.github.branch.default()
            for read in range(self.MERGEABLE_REREADS + 1):
                if read:
                    await asyncio.sleep(self.MERGEABLE_PAUSE)
                current = await self.github.pr.get(number)
                if current.state != "open":
                    raise FlowError(f"{reference} is no longer open ({current.state})")
                if current.base != target:
                    raise FlowError(f"{reference} targets {current.base}, expected {target}")
                if current.draft:
                    raise FlowError(f"{reference} is a draft")
                if current.mergeable is False:
                    return ReadyToMerge(
                        sha=current.sha, checks=ChecksResult(waited=False), conflict=True
                    )
                if current.mergeable is True:
                    break

        async with self.part(self.PARTS[1]):
            checks = await WaitForChecks(self.github, self.reporter).perform(
                number, current.sha, timeout=timeout, interval=interval, grace=grace
            )
            failed = checks.failed
            if failed:
                names = ", ".join(check.name for check in failed)
                raise FlowError(f"{reference} has failed checks: {names}")
        return ReadyToMerge(sha=current.sha, checks=checks)
