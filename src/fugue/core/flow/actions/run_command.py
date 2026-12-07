"""Run a custom command."""

import shlex
from pathlib import Path

from fugue.core.flow.actions.action import Action
from fugue.core.process import run_command
from fugue.core.reporting import Output, PartFinished, PartStarted
from fugue.models import CheckResult

KEEP = 20000
"""How much of a check's output is kept in its result, from the end, where failures are."""


class RunCommand(Action):
    async def perform(
        self, step: str, name: str, command: str, cwd: Path, *, timeout: float | None = None
    ) -> CheckResult:
        """Run a command in the worktree, streaming output and reporting it as a step part."""
        await self.reporter.report(PartStarted(step=step, part=name))
        result = await self._run(name, command, cwd, timeout)
        await self.reporter.report(
            PartFinished(step=step, part=name, ok=result.passed, detail=result.detail)
        )
        return result

    async def _run(self, name: str, command: str, cwd: Path, timeout: float | None) -> CheckResult:
        argv = shlex.split(command)
        await self.reporter.report(Output(stream="stdout", text=f"$ {command}"))

        async def out(line: str) -> None:
            await self.reporter.report(Output(stream="stdout", text=line.rstrip("\n")))

        async def err(line: str) -> None:
            await self.reporter.report(Output(stream="stderr", text=line.rstrip("\n")))

        try:
            done = await run_command(
                argv, cwd=cwd, timeout=timeout, on_stdout_line=out, on_stderr_line=err
            )
        except FileNotFoundError:
            await err(f"{argv[0]}: command not found")
            return CheckResult(name=name, command=command, passed=False, stderr="command not found")
        return CheckResult(
            name=name,
            command=command,
            passed=done.returncode == 0 and not done.timed_out,
            exit_code=done.returncode,
            timed_out=done.timed_out,
            seconds=done.duration_seconds,
            stdout=done.stdout[-KEEP:],
            stderr=done.stderr[-KEEP:],
        )
