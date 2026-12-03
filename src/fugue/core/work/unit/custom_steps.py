"""The custom steps a developer can add to a unit run."""

import shlex
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

type StepTitle = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\r\n]+$")
]
type StepText = Annotated[str, StringConstraints(pattern=r"\S")]


class CustomAgentStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["agent"]
    title: StepTitle
    instruction: StepText
    access: Literal["read_only", "write"]

    def display_name(self, position: int) -> str:
        return f"Custom agent {position}: {self.title}"


class CustomCommandStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["command"]
    name: StepTitle
    command: StepText

    @field_validator("command")
    @classmethod
    def check_command(cls, command: str) -> str:
        argv = shlex.split(command)
        if not argv or not argv[0]:
            raise ValueError("The command must name a program to run.")
        if "\0" in command:
            raise ValueError("The command cannot contain a null character.")
        return command

    def display_name(self, position: int) -> str:
        return f"Custom command {position}: {self.name}"


type CustomStep = Annotated[CustomAgentStep | CustomCommandStep, Field(discriminator="kind")]
type ScheduledStep = str | CustomStep
