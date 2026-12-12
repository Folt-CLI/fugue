"""Run a job on the adapter that is set for its role, and make sure the answer is right."""

import asyncio
import re
from collections.abc import Mapping
from contextlib import suppress

from fugue.config import AgentsConfig
from fugue.core.agents.adapter import AgentAdapter, AgentSession
from fugue.core.agents.job import Job
from fugue.core.agents.prompts import Role
from fugue.core.agents.work_thread import WorkAgentThread
from fugue.core.reporting import AgentFinished, AgentStarted, Reporter
from fugue.errors import AgentError, ConfigError

DEFAULT_PROVIDERS: Mapping[Role, str] = {
    Role.INTERVIEW: "claude",
    Role.LOGIC: "claude",
    Role.DELEGATOR: "claude",
    Role.PLAN: "claude",
    Role.IMPLEMENTATION: "codex",
    Role.REVIEWER: "codex",
    Role.RESOLVER: "claude",
    Role.LOOKUP: "claude",
    Role.CONVERSATION: "claude",
    Role.CUSTOM: "codex",
}
"""The SDK that takes each role unless it is set otherwise: Claude analyses, Codex builds and
reviews."""


class AgentRunner:
    """Runs jobs.

        runner = AgentRunner({"claude": ClaudeAdapter(), "codex": CodexAdapter()})
        answer = await runner.run(job, reporter)

    The adapter is chosen by the job's role. The agent is reported as started and finished, and
    what it writes is passed on as it is written. When the job has a template and the answer
    does not follow it, the agent is told what is missing in the same session and asked for the
    whole answer again, up to the job's retry limit or `RETRIES` by default.
    """

    RETRIES = 3

    def __init__(
        self,
        adapters: Mapping[str, AgentAdapter],
        providers: Mapping[Role, str] | None = None,
    ) -> None:
        self._adapters = dict(adapters)
        self._providers = {**DEFAULT_PROVIDERS, **(providers or {})}

    @classmethod
    def configured(
        cls, adapters: Mapping[str, AgentAdapter], config: AgentsConfig | None = None
    ) -> "AgentRunner":
        """A runner that follows the `agents.<role>_provider` settings."""
        config = config or AgentsConfig.load()
        chosen = {
            Role.DELEGATOR: config.delegator_provider,
            Role.PLAN: config.plan_provider,
            Role.IMPLEMENTATION: config.implementation_provider,
            Role.REVIEWER: config.reviewer_provider,
        }
        return cls(adapters, {role: kit for role, kit in chosen.items() if kit})

    def adapter_for(self, role: Role) -> AgentAdapter:
        """The adapter that takes this role."""
        provider = self._providers[role]
        adapter = self._adapters.get(provider)
        if adapter is None:
            raise ConfigError(
                f"the {role.value} agent is set to {provider!r}, which is not available. "
                f"Available: {', '.join(self._adapters) or 'none'}"
            )
        return adapter

    async def run(self, job: Job, reporter: Reporter) -> str:
        """The agent's answer to the job, checked against its template."""
        adapter = self.adapter_for(job.role)
        thread = WorkAgentThread(job, reporter)
        # The graph can repeatedly cancel its step tasks while it shuts down.
        # Keep session cleanup in a task that the graph cannot cancel directly.
        task = asyncio.create_task(self._run(job, reporter, adapter, thread))
        thread.job_task = task
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if not thread.ended:
                task.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.shield(task)
            raise

    async def _run(
        self, job: Job, reporter: Reporter, adapter: AgentAdapter, thread: WorkAgentThread
    ) -> str:
        work_agents = reporter.work_agents if job.role is not Role.LOOKUP else None
        if work_agents is not None:
            work_agents[job.name] = thread
        session: AgentSession | None = None
        failed = True
        error = ""
        try:
            await reporter.report(AgentStarted(agent=job.name, role=job.role.value))
            session = await adapter.open(job, thread.show)
            answer = await thread.answer(session, job.input)
            retries = self.RETRIES if job.retries is None else job.retries
            for attempt in range(retries + 1):
                problems = self._problems(job, answer)
                if not problems:
                    failed = False
                    return answer
                if attempt == retries:
                    raise AgentError(
                        f"the {job.name} agent's answer still does not follow "
                        f"{job.template.name if job.template else 'its template'} after "
                        f"{retries} retries: {'; '.join(problems)}"
                    )
                answer = await thread.answer(session, self._correction(problems))
            raise AssertionError("unreachable")  # the loop always returns or raises
        except Exception as failure:
            error = str(failure)
            raise
        finally:
            kept = (
                not failed
                and session is not None
                and work_agents is not None
                and reporter.keep_work_sessions
                and thread.keep_finished(session)
            )
            try:
                if not kept:
                    thread.stop(failed=failed)
                    if session is not None:
                        await session.close()
            except Exception as failure:
                failed = True
                thread.stop(failed=True)
                error = error or str(failure)
                raise
            finally:
                if not kept and work_agents is not None:
                    work_agents.pop(job.name, None)
                try:
                    if not kept:
                        await thread.report_ended(error)
                finally:
                    await reporter.report(AgentFinished(agent=job.name, failed=failed))

    @staticmethod
    def _problems(job: Job, answer: str) -> list[str]:
        if job.also_accepts and re.match(job.also_accepts, answer):
            return []
        problems = job.template.missing(answer) if job.template is not None else []
        if not problems and job.check is not None:
            problems = job.check(answer)
        return problems

    @staticmethod
    def _correction(problems: list[str]) -> str:
        return (
            "Your answer does not follow the template:\n"
            + "\n".join(f"- {problem}" for problem in problems)
            + "\n\nSend the whole answer again, following the template exactly."
        )
