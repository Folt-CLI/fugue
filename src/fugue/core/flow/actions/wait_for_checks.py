"""Wait for the checks on a commit to finish."""

import asyncio
import time
from collections.abc import Sequence

from fugue.core.flow.actions.action import Action
from fugue.core.reporting import Message
from fugue.errors import FlowError, GitHubError
from fugue.models import Check, ChecksResult


class WaitForChecks(Action):
    async def perform(
        self,
        number: int,
        sha: str,
        *,
        timeout: float,
        interval: float,
        grace: float,
        fail_on_cancelled: bool = False,
    ) -> ChecksResult:
        """Poll the checks on `sha` of pull request `number` until every one has finished.

        Checks start a little after a push, so none showing at first is normal: after `grace`
        seconds with none, the repository is taken to have none and the result says so. Running
        past `timeout` seconds is an error."""
        started = time.monotonic()
        last = ""
        while True:
            checks = await self.github.pr.checks(number, sha=sha)
            waited = time.monotonic() - started
            if not checks and grace <= timeout and waited >= grace:
                await self.reporter.report(
                    Message(
                        text=f"No checks appeared on {sha[:7]}: nothing to wait for",
                        level="warning",
                    )
                )
                return ChecksResult(waited=False)
            if checks and all(check.outcome != "running" for check in checks):
                return ChecksResult(checks=tuple(checks), fail_on_cancelled=fail_on_cancelled)
            if waited >= timeout:
                message = f"the checks on {sha[:7]} did not finish in {timeout:.0f} seconds"
                running = ", ".join(check.name for check in checks if check.outcome == "running")
                if running:
                    message = f"{message}: {running}"
                raise FlowError(message)
            summary = self._summary(checks)
            if summary != last:
                last = summary
                await self.reporter.report(Message(text=summary))
            await asyncio.sleep(interval)

    async def failure_log(self, result: ChecksResult, *, allow_unavailable: bool = False) -> str:
        parts = []
        for check in result.failed:
            part = f"## {check.name}: {check.conclusion}\n{check.url}"
            if check.id is not None:
                try:
                    excerpt = await self.github.pr.check_log(check.id)
                except GitHubError:
                    if not allow_unavailable:
                        raise
                    part += "\n\nLog unavailable."
                else:
                    part += f"\n\n```\n{excerpt}\n```"
            parts.append(part)
        return "\n\n".join(parts)

    @staticmethod
    def _summary(found: Sequence[Check]) -> str:
        if not found:
            return "Waiting for the checks to start"
        running = [c.name for c in found if c.outcome == "running"]
        return f"Waiting for {len(running)} of {len(found)} checks: {', '.join(running)}"
