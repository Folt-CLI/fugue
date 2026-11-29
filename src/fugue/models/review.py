"""Artifacts on an issue, and the reviews, comments and threads on a pull request."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class Artifact(BaseModel):
    """A document attached to an issue (GitHub's issue artifacts): the unit's plan, an M's logic.
    Each edit is kept as a version; this is the latest."""

    model_config = ConfigDict(frozen=True)

    number: int
    id: int
    type: str
    name: str
    body: str
    url: str
    updated_at: datetime | None = None


class ReviewComment(BaseModel):
    """A comment on a line of a pull request's diff, to be posted as part of a review."""

    model_config = ConfigDict(frozen=True)

    path: str
    line: int
    body: str
    side: Literal["RIGHT", "LEFT"] = "RIGHT"


class Review(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    state: str
    url: str


class ThreadComment(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    author: str
    body: str


class ReviewThread(BaseModel):
    """A conversation about a line of code, with its comments in order. It can be resolved."""

    model_config = ConfigDict(frozen=True)

    id: str
    resolved: bool
    path: str
    line: int | None = None
    comments: tuple[ThreadComment, ...] = ()
