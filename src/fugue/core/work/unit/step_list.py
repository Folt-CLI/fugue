"""Rules for a proposed list of a unit run's steps."""

from collections import Counter

from pydantic import BaseModel, ConfigDict, Field

from fugue.core.reporting import PlannedStep
from fugue.core.work.config import WorkConfig
from fugue.core.work.unit.custom_steps import CustomAgentStep, CustomCommandStep, ScheduledStep
from fugue.core.work.unit.nodes import PREFIX, STAGES, FixNode, UnitStep
from fugue.errors import FlowError

_PREFIX = tuple(node.stage for node in PREFIX)
_NODES: dict[str, type[UnitStep]] = (
    STAGES | {node.stage: node for node in PREFIX} | {FixNode.stage: FixNode}
)
_REQUIRED = ("implement", "check_commits")
_NEEDS = {
    "ready": ("plan",),
    "implement": ("plan",),
    "check_commits": ("implement",),
    "gate": ("implement",),
    "push": ("check_commits",),
    "review": ("push",),
    "checks": ("push",),
    "done": ("check_commits",),
}


class UnitStepList(BaseModel):
    """The whole list of stage keys and custom steps, with `fix` last as the failure step.

    Repeated stages use the same key. Their positions in the list determine their order and
    their numbered display names.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    steps: tuple[ScheduledStep, ...] = Field(
        description="The whole list of stage keys and custom steps, ending in fix."
    )

    @classmethod
    def from_pipeline(cls, pipeline: tuple[ScheduledStep, ...]) -> "UnitStepList":
        return cls(steps=(*_PREFIX, *pipeline, FixNode.stage))

    def check(self, proposal: "UnitStepList", *, started: int, has_plan: bool) -> None:
        """Refuse a proposal with a reason. `started` counts scheduled positions that have
        started, including the active step. `has_plan` says whether the ticket has a plan.
        """
        if not 0 <= started < len(self.steps):
            raise FlowError("The started step count is outside the current schedule.")

        steps = proposal.steps
        for position in range(started):
            if position >= len(steps) or steps[position] != self.steps[position]:
                name = self._names()[position]
                raise FlowError(f"Cannot change '{name}' because it has already started.")

        if steps[: len(_PREFIX)] != _PREFIX:
            raise FlowError("The first four steps must stay in their original order.")
        if steps[-1] != FixNode.stage or steps.count(FixNode.stage) != 1:
            raise FlowError("'Fix what failed' must stay at the end as the failure step.")
        for required in _REQUIRED:
            if required not in steps:
                raise FlowError(f"'{_NODES[required].name}' cannot be removed.")

        seen = {"plan"} if has_plan else set()
        for position, stage in enumerate(proposal.pipeline, 1):
            if not isinstance(stage, str):
                needs_implementation = isinstance(stage, CustomCommandStep) or (
                    isinstance(stage, CustomAgentStep) and stage.access == "write"
                )
                if needs_implementation and "implement" not in seen:
                    raise FlowError(
                        f"'{stage.display_name(position)}' needs '{_NODES['implement'].name}' "
                        "earlier in the list."
                    )
                continue
            if stage not in STAGES:
                if stage in _PREFIX:
                    raise FlowError(
                        f"'{_NODES[stage].name}' can only run once in the first four steps."
                    )
                raise FlowError(f"Unknown unit step '{stage}'.")
            for required in _NEEDS.get(stage, ()):
                if required not in seen:
                    raise FlowError(
                        f"'{_NODES[stage].name}' needs '{_NODES[required].name}' "
                        "earlier in the list."
                    )
            if stage == "implement":
                seen.difference_update(("check_commits", "push"))
            seen.add(stage)

        if "check_commits" not in seen:
            raise FlowError("'Check the commits' must follow the last 'Implement the change' step.")

    def outline(self, config: WorkConfig) -> tuple[PlannedStep, ...]:
        """Show the steps of a checked list with their parts and numbered display names."""
        return tuple(
            PlannedStep(
                name=name,
                parts=_NODES[stage].parts(config)
                if isinstance(stage, str)
                else (stage.name,)
                if isinstance(stage, CustomCommandStep)
                else (),
            )
            for stage, name in zip(self.steps, self._names(), strict=True)
        )

    @property
    def pipeline(self) -> tuple[ScheduledStep, ...]:
        return self.steps[len(_PREFIX) : -1]

    @staticmethod
    def stage_names() -> dict[str, str]:
        return {stage: node.name for stage, node in _NODES.items()}

    def _names(self) -> tuple[str, ...]:
        counts: Counter[str] = Counter()
        names = []
        for position, stage in enumerate(self.steps, 1 - len(_PREFIX)):
            if isinstance(stage, str):
                counts[stage] += 1
                names.append(_NODES[stage].display_name(counts[stage]))
            else:
                names.append(stage.display_name(position))
        return tuple(names)
