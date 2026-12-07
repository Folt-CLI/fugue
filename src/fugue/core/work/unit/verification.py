"""Verification still due after a step or the conversation changes the worktree."""

from enum import StrEnum

from fugue.core.work.unit.custom_steps import CustomAgentStep, CustomCommandStep, ScheduledStep


class Verification(StrEnum):
    COMMITS = "check_commits"
    PUSH = "push"
    COMPLETE = "complete"

    @staticmethod
    def skips(step: ScheduledStep, *, push_enabled: bool) -> bool:
        """A repair may revisit a previously run step whose remaining runs were removed."""
        return not push_enabled and step in ("push", "review", "checks")

    def after(self, step: ScheduledStep) -> "Verification":
        if (
            step == "implement"
            or isinstance(step, CustomCommandStep)
            or (isinstance(step, CustomAgentStep) and step.access == "write")
        ):
            return self.COMMITS
        if self is self.COMMITS and step == "check_commits":
            return self.PUSH
        if self is self.PUSH and step == "push":
            return self.COMPLETE
        return self

    def required(self, *, push_enabled: bool) -> tuple[str, ...]:
        steps = []
        if self is self.COMMITS:
            steps.append(self.COMMITS.value)
        if push_enabled and self is not self.COMPLETE:
            steps.append(self.PUSH.value)
        return tuple(steps)
