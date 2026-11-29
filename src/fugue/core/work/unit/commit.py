"""What a unit's commit says: the tag and number Fugue gives it, and the title and body the
implementation agent writes."""

import re

from pydantic import BaseModel, ConfigDict

from fugue.models import Ticket


class UnitCommit(BaseModel):
    """What the implementation agent returns with its work: the short explanation (the title)
    and the body that says why the commit exists and what it changes."""

    model_config = ConfigDict(frozen=True)

    title: str
    body: str


class CommitMessage:
    """The message of a unit's commit: `<Tag>[#<unit>]: <title>`, a blank line, then the body.

    The tag is the type of the M for a Task (`Feature`, `Bug`, `Maintenance`), and the unit's own
    type for a Test or a Documentation. The number is the unit's own, so each unit finds its
    commits.

        message = CommitMessage(unit, parent)
        message.problems(commit)         # what is wrong with what the agent wrote, if anything
        message.render(commit)           # the text to commit
    """

    OWN_TAG = ("Test", "Documentation")
    LONGEST_SUBJECT = 72
    PROVIDERS = re.compile(
        r"\b(claude|codex|anthropic|openai|chatgpt|gpt-?\d*|gemini|copilot|llm)\b", re.IGNORECASE
    )

    def __init__(self, unit: Ticket, parent: Ticket) -> None:
        self._unit = unit
        self._parent = parent

    @property
    def tag(self) -> str:
        """The type written before the number."""
        return (
            self._unit.issue_type
            if self._unit.issue_type in self.OWN_TAG
            else (self._parent.issue_type)
        )

    def subject(self, commit: UnitCommit) -> str:
        return f"{self.tag}[#{self._unit.number}]: {commit.title.strip()}"

    def render(self, commit: UnitCommit) -> str:
        return f"{self.subject(commit)}\n\n{commit.body.strip()}\n"

    def problems(self, commit: UnitCommit) -> list[str]:
        """What is wrong with the commit, in words the agent can act on. Empty when it is fine."""
        found: list[str] = []
        if not commit.title.strip():
            found.append("the title is empty")
        elif "\n" in commit.title.strip():
            found.append("the title must be one line")
        elif len(self.subject(commit)) > self.LONGEST_SUBJECT:
            found.append(
                f"the title makes the subject {len(self.subject(commit))} characters long; "
                f"keep it to {self.LONGEST_SUBJECT} with the tag"
            )
        if re.match(r"^\w+\[#\d+\]", commit.title.strip()):
            found.append("the title must not start with a tag: Fugue adds it")
        if not re.search(r"^\**Summary\**:?", commit.body, re.MULTILINE | re.IGNORECASE):
            found.append("the body must have a Summary: why the commit exists")
        if self.PROVIDERS.search(commit.title + "\n" + commit.body):
            found.append("the commit must not name an AI tool, model or provider; use roles")
        return found
