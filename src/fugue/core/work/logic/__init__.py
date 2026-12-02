"""The M flow: a Feature, a Bug or a Maintenance ticket."""

from fugue.core.work.logic.flow import LogicFlow
from fugue.core.work.logic.state import LogicState

__all__ = ["LogicFlow", "LogicState"]
