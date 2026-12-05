"""`fugue work N`: take one ticket through the flow its type calls for."""

from fugue.core.flow import Run, StepOutline
from fugue.core.github import Github
from fugue.core.reporting import Reporter
from fugue.core.work.config import WorkConfig
from fugue.core.work.logic import LogicAgents, LogicFlow
from fugue.core.work.question.flow import QuestionFlow
from fugue.core.work.result import WorkResult
from fugue.core.work.route import Route, Tier
from fugue.core.work.unit import UnitAgents, UnitFlow
from fugue.errors import FlowError


class Work:
    """The entry of `fugue work`: it looks at the ticket's type and hands the run to the flow
    for its tier. Each tier is a flow of its own, so each can grow without the others.

        result = await Work().run(5, reporter)

    The unit, M and Question flows each work their own issue types.
    """

    def __init__(
        self,
        github: Github | None = None,
        config: WorkConfig | None = None,
        agents: UnitAgents | None = None,
        logic_agents: LogicAgents | None = None,
    ) -> None:
        self.github = github or Github()
        self.config = config or WorkConfig.load()
        self.agents = agents
        self.logic_agents = logic_agents
        self._flow: UnitFlow | LogicFlow | QuestionFlow | None = None

    @property
    def current_run(self) -> Run | None:
        """The run once routing has chosen a flow."""
        return self._flow.current_run if self._flow is not None else None

    def steps(self) -> list[StepOutline]:
        """What is known before the ticket is read: the first steps of the unit flow. The rest
        arrive as an `OutlineChanged` event once the flow is chosen."""
        return self._unit().steps()

    async def run(self, number: int, reporter: Reporter) -> WorkResult:
        self._flow = None
        ticket = await self.github.issue.get(number)
        tier = Route.tier(number, ticket.issue_type)
        if ticket.issue_type == "Incident":
            raise FlowError(f"#{number} is an Incident: working Incidents is not built yet")
        if tier is Tier.QUESTION:
            self._flow = QuestionFlow(self.github, self.config)
            return await self._flow.run(number, reporter)
        flow = self._logic() if tier is Tier.LOGIC else self._unit()
        self._flow = flow
        return await flow.run(number, reporter)

    def _unit(self) -> UnitFlow:
        return UnitFlow(self.github, self.config, self.agents)

    def _logic(self) -> LogicFlow:
        return LogicFlow(self.github, self.config, self.logic_agents)
