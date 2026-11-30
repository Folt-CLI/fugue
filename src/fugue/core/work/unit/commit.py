"""What a unit's commits must look like. The implementation agent writes them; Fugue checks them."""

import re

from fugue.core.gitops import CommitInfo
from fugue.models import Ticket


class CommitMessage:
    """The rules for the commits of a unit: `<Tag>[#<unit>]: <title>`, a blank line, then a body.

    The tag is the type of the M for a Task (`Feature`, `Bug`, `Maintenance`), and the unit's own
    type for a Test or a Documentation, or for any unit that has no M. The number is the unit's
    own, so each unit finds its commits.

        message = CommitMessage(unit, parent)
        message.expected                  # `Feature[#12]: `, what every subject starts with
        message.problems(commit)          # what is wrong with a commit, if anything
    """

    OWN_TAG = ("Test", "Documentation")
    LONGEST_SUBJECT = 72
    PROVIDERS = re.compile(
        r"\b(claude|codex|anthropic|openai|chatgpt|gpt-?\d*|gemini|copilot|llm)\b", re.IGNORECASE
    )

    def __init__(self, unit: Ticket, parent: Ticket | None) -> None:
        self._unit = unit
        self._parent = parent

    @property
    def tag(self) -> str:
        """The type written before the number."""
        if self._parent is None or self._unit.issue_type in self.OWN_TAG:
            return self._unit.issue_type
        return self._parent.issue_type

    @property
    def expected(self) -> str:
        """What the subject of every commit of this unit starts with."""
        return f"{self.tag}[#{self._unit.number}]: "

    def problems(self, commit: CommitInfo) -> list[str]:
        """What is wrong with the commit, in words the agent can act on. Empty when it is fine."""
        found: list[str] = []
        label = commit.sha[:7]
        if not commit.subject.startswith(self.expected):
            found.append(f"{label}: the subject must start with `{self.expected}`")
        elif not commit.subject[len(self.expected) :].strip():
            found.append(f"{label}: the subject has no title after `{self.expected}`")
        if len(commit.subject) > self.LONGEST_SUBJECT:
            found.append(
                f"{label}: the subject is {len(commit.subject)} characters; "
                f"keep it to {self.LONGEST_SUBJECT}"
            )
        if not re.search(r"^\**Summary\**:?", commit.body, re.MULTILINE | re.IGNORECASE):
            found.append(f"{label}: the body must have a Summary: why the commit exists")
        if re.search(r"^co-authored-by:", commit.body, re.MULTILINE | re.IGNORECASE):
            found.append(f"{label}: remove the Co-Authored-By line")
        if self.PROVIDERS.search(f"{commit.subject}\n{commit.body}"):
            found.append(f"{label}: it must not name an AI tool, model or provider; use roles")
        return found
