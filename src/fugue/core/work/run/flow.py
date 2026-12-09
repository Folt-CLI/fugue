"""Run an M's units in batches."""

from fugue.core.flow import Flow
from fugue.core.github import Github
from fugue.core.reporting import Reporter
from fugue.core.work.config import WorkConfig
from fugue.core.work.result import WorkResult
from fugue.core.work.run.nodes import ReadTicketNode
from fugue.core.work.run.state import RunState
from fugue.core.work.unit.agents import UnitAgents
from fugue.core.work.unit.sdk_agents import SdkUnitAgents


class RunFlow(Flow[WorkConfig, RunState, WorkResult]):
    name = "run"
    config_type = WorkConfig
    state_type = RunState
    result_type = WorkResult
    start = ReadTicketNode

    def __init__(
        self,
        github: Github | None = None,
        config: WorkConfig | None = None,
        agents: UnitAgents | None = None,
    ) -> None:
        super().__init__(github, config)
        self.agents = agents or SdkUnitAgents.default(self.github)

    async def run(self, number: int, reporter: Reporter) -> WorkResult:
        state = RunState(number=number, agents=self.agents)
        try:
            return await self.execute(state, reporter, f"#{number}")
        finally:
            if state.lock is not None:
                state.lock.release()
