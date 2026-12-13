"""Answers to decisions raised by the resolver."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class AnswerSource(StrEnum):
    TICKET = "ticket"
    DEVELOPER = "developer"


class SettledDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    question: str
    source: AnswerSource
    answer: str
    choice: str | None = None
    ticket: int | None = None
    quote: str | None = None
    recommended: str | None = None


def decision_key(question: str) -> str:
    return " ".join(question.split()).casefold()
