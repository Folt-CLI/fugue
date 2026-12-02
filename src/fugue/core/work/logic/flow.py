"""The flow of an M: a Feature, a Bug or a Maintenance ticket."""

from fugue.core.flow import Flow, MoveStatus, StepOutline
from fugue.core.github import Github
from fugue.core.reporting import Message, Reporter
from fugue.core.work.config import WorkConfig
from fugue.core.work.logic.agents import LogicAgents
from fugue.core.work.logic.nodes import PIPELINE, ReadTicketNode
from fugue.core.work.logic.sdk_agents import SdkLogicAgents
from fugue.core.work.logic.state import LogicState
from fugue.core.work.result import WorkResult
from fugue.errors import FugueError


class LogicFlow(Flow[WorkConfig, LogicState, WorkResult]):
    """One M, from reading it to its unit tickets.

        result = await LogicFlow().run(5, reporter)

    To add a step, write its node in `nodes.py`, change the return type of the node before it and
    add it to `PIPELINE`.
    """

    name = "logic"
    config_type = WorkConfig
    state_type = LogicState
    result_type = WorkResult
    start = ReadTicketNode

    def __init__(
        self,
        github: Github | None = None,
        config: WorkConfig | None = None,
        agents: LogicAgents | None = None,
    ) -> None:
        super().__init__(github, config)
        self.agents = agents or SdkLogicAgents.default(self.github)

    def steps(self) -> list[StepOutline]:
        return [StepOutline(node.name, node.parts(self.config)) for node in PIPELINE]

    async def run(self, number: int, reporter: Reporter) -> WorkResult:
        state = LogicState(number=number, agents=self.agents)
        try:
            return await self.execute(state, reporter, f"#{number}")
        except FugueError:
            await self._put_back(state, reporter)
            raise

    async def _put_back(self, state: LogicState, reporter: Reporter) -> None:
        """A run that stops after moving the M to S1 puts it back to S0, because a run starts only
        on S0. With units created the M stays where it is: it cannot be run again anyway."""
        if not state.started or state.units:
            return
        try:
            await MoveStatus(self.github, reporter).perform(
                state.number, field=self.config.status_field, to=self.config.todo_status
            )
        except FugueError as error:
            await reporter.report(
                Message(
                    text=f"#{state.number} could not be put back to "
                    f"{self.config.todo_status}: {error}",
                    level="warning",
                )
            )
