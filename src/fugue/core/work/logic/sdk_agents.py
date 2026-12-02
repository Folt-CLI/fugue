"""The M flow's agents, run on the SDKs.

Agents are given everything they need in the job: the M ticket and what it builds on. They have no
tool to search tickets, and what they write goes back to the ticket.
"""

from fugue.core.agents import Access, AgentRunner, Job, Prompts, Role
from fugue.core.agents.claude import ClaudeAdapter
from fugue.core.agents.codex import CodexAdapter
from fugue.core.agents.tools import UserTools
from fugue.core.flow import RecordAnswer
from fugue.core.github import Github
from fugue.core.reporting import Reporter
from fugue.core.work.logic.agents import LogicAgents
from fugue.core.work.logic.state import LogicState
from fugue.core.work.logic.versions import Analysis, VersionAnswer
from fugue.models import Ticket


class SdkLogicAgents(LogicAgents):
    """The analysis agent of an M, as a job for the runner.

    agents = SdkLogicAgents.default(github)
    """

    TURNS = 60
    SECONDS = 1800.0

    def __init__(self, runner: AgentRunner, prompts: Prompts, github: Github) -> None:
        self._runner = runner
        self._prompts = prompts
        self._github = github

    @classmethod
    def default(cls, github: Github) -> "SdkLogicAgents":
        """The agents with the adapters that exist so far."""
        return cls(
            AgentRunner({"claude": ClaudeAdapter(), "codex": CodexAdapter()}), Prompts(), github
        )

    async def analyse(
        self, state: LogicState, reporter: Reporter, *, first: int, request: str = ""
    ) -> Analysis:
        """Read the M, what it builds on and the code, ask the developer what the ticket cannot
        settle, and write the versions and the Analysis that compares them. The first round
        writes the versions from the ticket, a later one writes what the developer asked for."""
        ticket = state.read_ticket
        state.analyses += 1
        name = "analysis" if state.analyses == 1 else f"analysis {state.analyses}"
        response = self._prompts.analysis_response()
        version = self._prompts.artifact("version")
        github = self._github

        async def record(question: str, answer: str) -> None:
            await RecordAnswer(github, reporter).perform(ticket.number, question, answer)

        job = Job(
            role=Role.LOGIC,
            name=name,
            instructions=(
                f"{self._prompts.agent(Role.LOGIC)}\n\n## The response template for the Analysis"
                f"\n\n{response.text}\n\n## The version template\n\n{version.text}"
            ),
            input=self._input(ticket, state, first, request),
            cwd=github.repository.root,
            access=Access.READ_ONLY,
            template=response,
            tools=tuple(UserTools.for_role(Role.LOGIC, reporter, name, record=record)),
            max_turns=self.TURNS,
            timeout=self.SECONDS,
            check=lambda answer: VersionAnswer.problems(answer, first=first, template=version),
        )
        return VersionAnswer.parse(await self._runner.run(job, reporter))

    @staticmethod
    def _input(ticket: Ticket, state: LogicState, first: int, request: str) -> str:
        parts = [
            f"Write the logic for this M ticket. Number your versions from {first}.\n",
            f"# The M ticket #{ticket.number}: {ticket.title}\n\n{ticket.body}\n",
        ]
        if state.builds_on:
            parts.append("# What it builds on\n")
            parts += [f"## #{t.number}: {t.title}\n\n{t.body}\n" for t in state.builds_on]
        else:
            parts.append("# What it builds on\n\nIt names no earlier ticket.\n")
        if state.versions:
            parts.append("# The versions already written\n")
            parts += [f"## `{v.file}`\n\n{v.text}" for v in state.versions]
        if request:
            parts.append(
                f"# What the developer asks for\n\n{request}\n\nWrite it as a new version, and "
                "give the Analysis again with every version in it."
            )
        return "\n".join(parts)
