"""A pull request, and the checks that ran on it."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class PullRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    number: int
    title: str
    body: str = ""
    state: Literal["open", "closed", "merged"]
    draft: bool = False
    head: str
    base: str
    sha: str
    labels: tuple[str, ...] = Field(default_factory=tuple)
    author: str = ""
    mergeable: bool | None = None
    updated_at: datetime
    url: str


class Check(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    status: str
    conclusion: str | None = None
    url: str = ""
    id: int | None = None

    @property
    def outcome(self) -> Literal["passed", "failed", "running", "skipped"]:
        if self.status != "completed":
            return "running"
        if self.conclusion in ("success", "neutral"):
            return "passed"
        if self.conclusion in ("skipped", "cancelled"):
            return "skipped"
        return "failed"


class ChecksResult(BaseModel):
    """How the checks on a commit ended. `waited` is False when none ever appeared."""

    model_config = ConfigDict(frozen=True)

    checks: tuple[Check, ...] = ()
    waited: bool = True
    fail_on_cancelled: bool = False

    @property
    def failed(self) -> tuple[Check, ...]:
        return tuple(
            check
            for check in self.checks
            if check.outcome == "failed"
            or (
                self.fail_on_cancelled
                and check.status == "completed"
                and check.conclusion == "cancelled"
            )
        )

    @property
    def passed(self) -> bool:
        return not self.failed
