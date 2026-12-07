"""The delivery flow for an open pull request."""

from fugue.core.flow import Flow
from fugue.core.reporting import Reporter
from fugue.core.work.config import WorkConfig
from fugue.core.work.delivery.nodes import ReadTicketNode
from fugue.core.work.delivery.state import DeliveryState
from fugue.core.work.result import WorkResult


class DeliveryFlow(Flow[WorkConfig, DeliveryState, WorkResult]):
    """Deliver an M or a standalone unit through its pull request."""

    name = "delivery"
    config_type = WorkConfig
    state_type = DeliveryState
    result_type = WorkResult
    start = ReadTicketNode

    async def run(self, number: int, reporter: Reporter) -> WorkResult:
        state = DeliveryState(number=number)
        try:
            return await self.execute(state, reporter, f"#{number}")
        finally:
            try:
                if state.pull_lock is not None:
                    state.pull_lock.release()
            finally:
                if state.lock is not None:
                    state.lock.release()
