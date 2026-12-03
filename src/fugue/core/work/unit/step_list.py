"""Rules for a proposed list of a unit run's steps."""

from collections import Counter

from pydantic import BaseModel, ConfigDict, Field

from fugue.core.reporting import OutlineChanged, PlannedStep, Reporter
from fugue.core.work.config import WorkConfig
from fugue.core.work.unit.custom_steps import CustomAgentStep, CustomCommandStep, ScheduledStep
from fugue.core.work.unit.nodes import PREFIX, STAGES, FixNode, UnitStep
from fugue.core.work.unit.state import UnitState
from fugue.core.work.unit.verification import Verification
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
        self.check_structure(proposal, started=started)
        proposal._check_order(has_plan=has_plan)

    def check_structure(self, proposal: "UnitStepList", *, started: int) -> None:
        """Protect started positions and required steps before adding verification."""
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

    def _check_order(self, *, has_plan: bool) -> None:
        seen = {"plan"} if has_plan else set()
        for position, stage in enumerate(self.pipeline, 1):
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

    def with_verification(
        self, position: int, due: Verification, *, gate_enabled: bool, push_enabled: bool
    ) -> "UnitStepList":
        return self._with_insertions(
            self._verification_insertions(
                position, due, gate_enabled=gate_enabled, push_enabled=push_enabled
            )
        )

    def _verification_insertions(
        self, position: int, due: Verification, *, gate_enabled: bool, push_enabled: bool
    ) -> dict[int, tuple[str, ...]]:
        """Reuse scheduled checks on the same changes and fill gaps before delivery."""
        pipeline = self.pipeline
        insertions: dict[int, tuple[str, ...]] = {}
        last_push = (
            max((index for index, stage in enumerate(pipeline) if stage == "push"), default=-1)
            if push_enabled
            else -1
        )
        for index in range(position, len(pipeline)):
            step = pipeline[index]
            if Verification.skips(step, gate_enabled=gate_enabled, push_enabled=push_enabled):
                continue
            if step == "gate" and due is Verification.COMMITS:
                insertions[index] = ("check_commits",)
                due = Verification.GATE
            elif step in ("push", "review", "checks") or (step == "done" and index > last_push):
                required = due.required(
                    gate_enabled=gate_enabled, push_enabled=push_enabled and step != "push"
                )
                if required:
                    insertions[index] = required
                due = Verification.COMPLETE
            due = due.after(step, gate_enabled=gate_enabled)
        required = due.required(gate_enabled=gate_enabled, push_enabled=push_enabled)
        if required:
            insertions[len(pipeline)] = required
        return insertions

    def _with_insertions(self, insertions: dict[int, tuple[str, ...]]) -> "UnitStepList":
        if not insertions:
            return self
        steps: list[ScheduledStep] = []
        for index, step in enumerate(self.pipeline):
            steps.extend(insertions.get(index, ()))
            steps.append(step)
        steps.extend(insertions.get(len(self.pipeline), ()))
        return self.from_pipeline(tuple(steps))

    @classmethod
    async def schedule_verification(
        cls, state: UnitState, config: WorkConfig, reporter: Reporter
    ) -> None:
        before = cls.from_pipeline(state.pipeline)
        insertions = before._verification_insertions(
            state.next_position,
            state.verification,
            gate_enabled=state.gate_enabled,
            push_enabled=state.push_enabled,
        )
        if not insertions:
            return

        def shifted(position: int) -> int:
            return position + sum(len(steps) for i, steps in insertions.items() if i <= position)

        # A repair can be replaying steps that ran before. Keep their positions in the new list.
        state.started = shifted(state.started - 1) + 1
        state.implementation_position = shifted(state.implementation_position)
        state.format_tries = {
            shifted(position): tries for position, tries in state.format_tries.items()
        }
        state.custom_agent_attempts = {
            shifted(position): attempts
            for position, attempts in state.custom_agent_attempts.items()
        }
        await before._with_insertions(insertions).apply(state, config, reporter)

    async def apply(self, state: UnitState, config: WorkConfig, reporter: Reporter) -> None:
        position = state.next_position
        if state.pause_changed is not None:
            previous = state.pipeline[position : position + 1]
            following = self.pipeline[position : position + 1]
            if previous != following or (
                following
                and Verification.skips(
                    following[0], gate_enabled=state.gate_enabled, push_enabled=state.push_enabled
                )
            ):
                state.pause_changed.set()
        state.pipeline = self.pipeline
        await reporter.report(UnitStepsChanged(steps=self.outline(config), schedule=self))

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


class UnitStepsChanged(OutlineChanged):
    """The updated step list, including the definitions of its custom steps."""

    schedule: UnitStepList
