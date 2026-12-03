"""Verification still due after a step or the conversation changes the worktree."""

from enum import StrEnum

from fugue.core.work.unit.custom_steps import CustomAgentStep, CustomCommandStep, ScheduledStep


class Verification(StrEnum):
    COMMITS = "check_commits"
    GATE = "gate"
    PUSH = "push"
    COMPLETE = "complete"

    @staticmethod
    def skips(step: ScheduledStep, *, gate_enabled: bool, push_enabled: bool) -> bool:
        """A repair may revisit a previously run step whose remaining runs were removed."""
        return (not gate_enabled and step == "gate") or (
            not push_enabled and step in ("push", "review", "checks")
        )

    def after(self, step: ScheduledStep, *, gate_enabled: bool) -> "Verification":
        if (
            step == "implement"
            or isinstance(step, CustomCommandStep)
            or (isinstance(step, CustomAgentStep) and step.access == "write")
        ):
            return self.COMMITS
        if self is self.COMMITS and step == "check_commits":
            return self.GATE
        if self is self.GATE and step == "gate":
            return self.PUSH
        if step == "push" and (self is self.PUSH or (self is self.GATE and not gate_enabled)):
            return self.COMPLETE
        return self

    def required(self, *, gate_enabled: bool, push_enabled: bool) -> tuple[str, ...]:
        steps = []
        if self is self.COMMITS:
            steps.append(self.COMMITS.value)
        if gate_enabled and self in (self.COMMITS, self.GATE):
            steps.append(self.GATE.value)
        if push_enabled and self is not self.COMPLETE:
            steps.append(self.PUSH.value)
        return tuple(steps)
