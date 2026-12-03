"""Propose and confirm changes to a unit run's remaining steps."""

import json
from collections import Counter
from typing import Any

from pydantic import ValidationError

from fugue.core.agents.conversation_agent import ConversationAgent
from fugue.core.agents.tools import QuestionReporter, Tool
from fugue.core.flow import Run
from fugue.core.github import Github
from fugue.core.reporting import Ask, PlannedStep
from fugue.core.work.config import WorkConfig
from fugue.core.work.unit.custom_steps import CustomAgentStep, CustomCommandStep
from fugue.core.work.unit.nodes import PREFIX
from fugue.core.work.unit.sdk_agents import PLAN_NAME
from fugue.core.work.unit.state import UnitState
from fugue.core.work.unit.step_list import UnitStepList
from fugue.errors import FlowError, FugueError


class UnitStepChanges:
    """Apply a confirmed schedule in memory and report its new checklist."""

    def __init__(self, run: Run, state: UnitState, github: Github, config: WorkConfig) -> None:
        self._run = run
        self._state = state
        self._github = github
        self._config = config

    def tools(self, questions: QuestionReporter) -> tuple[Tool, ...]:
        async def propose(args: dict[str, Any]) -> str:
            try:
                return await self._propose(UnitStepList.model_validate(args), questions)
            except ValidationError as error:
                return json.dumps({"error": error.errors()[0]["msg"]})
            except FugueError as error:
                return json.dumps({"error": str(error)})

        return (
            Tool(
                "read_unit_steps",
                "Read the entire unit step list, its started positions and the available keys.",
                {"type": "object", "properties": {}, "additionalProperties": False},
                self._read,
                read_only=True,
            ),
            Tool(
                "propose_unit_steps",
                "Propose the whole unit step list using keys from read_unit_steps and "
                "custom agent or command objects. "
                "Fugue checks the list and asks the developer to confirm before applying it.",
                UnitStepList.model_json_schema(),
                propose,
            ),
        )

    @property
    def _started(self) -> int:
        # The first four positions are fixed, even if they have not started.
        return len(PREFIX) + self._state.started

    async def _read(self, _: dict[str, Any]) -> str:
        schedule = UnitStepList.from_pipeline(self._state.pipeline)
        return json.dumps(
            {
                "steps": schedule.model_dump(mode="json")["steps"]
                if self._state.size is not None
                else None,
                "fixed_prefix_length": self._started,
                "stage_names": UnitStepList.stage_names(),
                "can_change": self._can_change,
            }
        )

    @property
    def _can_change(self) -> bool:
        state = self._state
        return (
            state.size is not None
            and not state.schedule_closed
            and self._run.executing
            and not self._run.read_only
        )

    def _current(self) -> UnitStepList:
        if not self._can_change:
            raise FlowError(
                "The unit step list is unavailable for changes at this point in the run."
            )
        return UnitStepList.from_pipeline(self._state.pipeline)

    async def _propose(self, requested: UnitStepList, questions: QuestionReporter) -> str:
        before = self._current()
        if requested == before:
            return "There is nothing to change."
        self._prepare(before, requested, has_plan=True)
        has_plan = bool(self._state.plan)
        first_plan_or_use = next(
            stage for stage in requested.pipeline if stage in ("plan", "ready", "implement")
        )
        if not has_plan and first_plan_or_use != "plan":
            plan = await self._github.artifact.find(self._state.number, PLAN_NAME)
            has_plan = bool(plan or self._state.plan)
        proposal, gate_enabled, push_enabled = self._prepare(before, requested, has_plan=has_plan)
        if proposal == before:
            return "There is nothing to change."
        outline = proposal.outline(self._config)
        answer = await questions.ask(
            Ask(
                text="Apply these changes to the unit steps?",
                body=self._preview(before, proposal, outline),
                asked_by=ConversationAgent.name,
            )
        )
        if answer.other or answer.values != ("yes",):
            return "The developer declined. The unit steps are unchanged."
        if self._current() == proposal:
            return "There is nothing to change."
        if self._prepare(before, requested, has_plan=has_plan) != (
            proposal,
            gate_enabled,
            push_enabled,
        ):
            raise FlowError("The verification needed has changed. Propose the change again.")
        state = self._state
        state.gate_enabled = gate_enabled
        state.push_enabled = push_enabled
        await proposal.apply(state, self._config, self._run.reporter)
        return "The unit steps were updated."

    def _prepare(
        self, before: UnitStepList, requested: UnitStepList, *, has_plan: bool
    ) -> tuple[UnitStepList, bool, bool]:
        current = self._current()
        if current != before:
            raise FlowError("The unit step list changed. Read it and propose the change again.")
        current.check_structure(requested, started=self._started)
        state = self._state
        previous = before.pipeline[state.started :]
        remaining = requested.pipeline[state.started :]
        gate_enabled = "gate" in remaining or (state.gate_enabled and "gate" not in previous)
        push_enabled = "push" in remaining or (state.push_enabled and "push" not in previous)
        if not push_enabled and ("review" in remaining or "checks" in remaining):
            raise FlowError(
                "Removing the push also requires removing the pending review and checks."
            )
        proposal = requested.with_verification(
            state.started, state.verification, gate_enabled=gate_enabled, push_enabled=push_enabled
        )
        current.check(proposal, started=self._started, has_plan=has_plan)
        return proposal, gate_enabled, push_enabled

    def _preview(
        self, before: UnitStepList, proposal: UnitStepList, outline: tuple[PlannedStep, ...]
    ) -> str:
        before_outline = before.outline(self._config)
        sections = [
            "### Before\n\n"
            + "\n".join(f"{i}. {step.name}" for i, step in enumerate(before_outline, 1)),
            "### After\n\n" + "\n".join(f"{i}. {step.name}" for i, step in enumerate(outline, 1)),
        ]
        for position, step in enumerate(proposal.pipeline, 1):
            if position <= self._state.started:
                continue
            if isinstance(step, CustomAgentStep):
                access = "read-only" if step.access == "read_only" else "write"
                details = f"Access: {access}\n\n" + self._code_block(step.instruction)
            elif isinstance(step, CustomCommandStep):
                details = self._code_block(step.command)
            else:
                continue
            sections.append(f"### {step.display_name(position)}\n\n{details}")
        removed = Counter(step for step in before.steps if isinstance(step, str)) - Counter(
            step for step in proposal.steps if isinstance(step, str)
        )
        gate_checks = ", ".join(self._config.gate)
        notices = {
            "gate": f"The removed gate will skip these checks: {gate_checks}."
            if gate_checks
            else "The gate being removed has no configured checks.",
            "review": "The removed review will no longer verify the change.",
            "checks": "The run will skip waiting for and verifying these pull request checks.",
        }
        names = UnitStepList.stage_names()
        for stage in ("start_analysis", "ready", "start_implementation", "start_review", "done"):
            notices[stage] = f"The status update from “{names[stage]}” will no longer be recorded."
        effects = [notice for stage, notice in notices.items() if stage in removed]
        if "push" in removed and "push" not in proposal.pipeline[self._state.started :]:
            effects.append("Nothing will be pushed after this change.")
        if effects:
            sections.append("### Effects\n\n" + "\n".join(f"- {effect}" for effect in effects))
        return "\n\n".join(sections)

    @staticmethod
    def _code_block(text: str) -> str:
        return "\n".join(f"    {line}" for line in text.split("\n"))
