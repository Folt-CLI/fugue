"""The sections a Question save publishes to the ticket body."""

import re
from collections.abc import Sequence

from fugue.core.flow import GatherBuildsOn, Sections
from fugue.core.work.question.idea import IdeaDecisions
from fugue.core.work.route import Route
from fugue.models import Artifact, Ticket


class QuestionBody:
    WRITTEN = ("Analysis", "Solution")
    M_TABLE = "| Ticket | Title | Type | Builds on | Carries |\n| --- | --- | --- | --- | --- |"

    def __init__(self, number: int, children: Sequence[Ticket]) -> None:
        self._m_table = "\n".join(
            [
                self.M_TABLE,
                *(
                    self._m_row(number, child)
                    for child in children
                    if Route.is_logic(child.issue_type)
                ),
            ]
        )

    def render(self, history: Sequence[Artifact], name: str, idea: str, *, url: str = "") -> str:
        rows = [self._idea_row(file.name, file.body, file.url) for file in history]
        rows.append(self._idea_row(name, idea, url, current=True))
        decisions = Sections.get(idea, IdeaDecisions.IN_FORCE)
        return (
            "## Analysis\n\n**Idea files**\n\n"
            + "\n".join(rows)
            + f"\n\n## Solution\n\n**{IdeaDecisions.IN_FORCE}**\n\n{decisions}"
            + f"\n\n**M tickets**\n\n{self._m_table}"
        )

    @classmethod
    def replace(cls, body: str, preview: str) -> str:
        for section in cls.WRITTEN:
            body = Sections.put(body, section, Sections.get(preview, section) or "")
        return body

    @classmethod
    def changed(cls, before: str, after: str) -> bool:
        return any(Sections.get(before, name) != Sections.get(after, name) for name in cls.WRITTEN)

    @staticmethod
    def _idea_row(name: str, body: str, url: str, *, current: bool = False) -> str:
        label = f"[`{name}`]({url})" if url else f"`{name}`"
        marker = " (current)" if current else ""
        changes = Sections.get(body, "What changed and why") or ""
        summary = " ".join(changes.removeprefix("- ").split())
        return f"- {label}{marker} — {summary}" if summary else f"- {label}{marker}"

    @staticmethod
    def _m_row(number: int, child: Ticket) -> str:
        scope = Sections.get(child.body, "Scope") or ""
        heading = rf"^(?:\*\*Agreed in #{number}\*\*|#+ Agreed in #{number})[ \t]*\n"
        agreed = re.search(heading + r"(.*?)(?=^(?:\*\*|#+ )|\Z)", scope, re.M | re.S)
        if agreed is None:
            citations = Sections.get(child.body, f"Agreed in #{number}") or ""
        else:
            citations = agreed[1]
        ids = ", ".join(dict.fromkeys(re.findall(r"\bC[1-9][0-9]*\b", citations))) or "—"
        builds_on = ", ".join(f"#{n}" for n in GatherBuildsOn.numbers(scope)) or "—"
        title = Sections.table_cell(child.title)
        return f"| #{child.number} | {title} | {child.issue_type} | {builds_on} | {ids} |"
