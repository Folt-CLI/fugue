"""A GitHub issue as Fugue sees it."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Ticket(BaseModel):
    model_config = ConfigDict(frozen=True)

    number: int
    id: int = 0
    title: str
    body: str = ""
    state: Literal["open", "closed"]
    state_reason: str | None = None
    labels: tuple[str, ...] = Field(default_factory=tuple)
    issue_type: str = ""
    author: str = ""
    comments: int = 0
    milestone: int | None = None
    assignees: tuple[str, ...] = Field(default_factory=tuple)
    closed_at: datetime | None = None
    updated_at: datetime
    url: str
