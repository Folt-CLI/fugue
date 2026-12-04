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
    M_HEADING = "**M tickets**"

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
            + f"\n\n{self.M_HEADING}\n\n{self._m_table}"
        )

    def with_m_row(self, solution: str, reference: str, row: str, *, replace: bool = False) -> str:
        """Add or replace a row in Solution, preserving text outside the M tickets table."""
        heading = re.search(rf"^{re.escape(self.M_HEADING)}[ \t]*$", solution, re.M)
        if heading is None:
            table = self._with_row(self._m_table, reference, row, replace=replace)
            return "\n\n".join(filter(None, (solution, self.M_HEADING, table)))

        existing = re.match(
            rf"\n+{re.escape(self.M_TABLE)}(?:\n\|[^\n]*)*", solution[heading.end() :]
        )
        if existing is None:
            raise ValueError("The Question's M tickets table has an unexpected format.")
        table = self._with_row(existing[0], reference, row, replace=replace)
        end = heading.end() + existing.end()
        return f"{solution[: heading.end()]}{table}{solution[end:]}"

    @staticmethod
    def _with_row(table: str, reference: str, row: str, *, replace: bool) -> str:
        prefix = f"| {reference} |"
        lines = table.split("\n")
        for index, line in enumerate(lines):
            if line.startswith(prefix):
                if replace:
                    lines[index] = row
                return "\n".join(lines)
        return f"{table}\n{row}"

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

    @classmethod
    def _m_row(cls, number: int, child: Ticket) -> str:
        scope = Sections.get(child.body, "Scope") or ""
        return cls.m_row(
            f"#{child.number}",
            child.title,
            child.issue_type,
            GatherBuildsOn.numbers(scope),
            cls.decision_ids(number, child.body),
        )

    @staticmethod
    def decision_ids(number: int, body: str) -> list[str]:
        scope = Sections.get(body, "Scope") or ""
        heading = rf"^(?:\*\*Agreed in #{number}\*\*|#+ Agreed in #{number})[ \t]*\n"
        agreed = re.search(heading + r"(.*?)(?=^(?:\*\*|#+ )|\Z)", scope, re.M | re.S)
        if agreed is None:
            citations = Sections.get(body, f"Agreed in #{number}") or ""
        else:
            citations = agreed[1]
        return list(dict.fromkeys(re.findall(r"\bC[1-9][0-9]*\b", citations)))

    @staticmethod
    def left_as_is(details: str, ticket: Ticket, idea: str) -> tuple[set[str], bool]:
        prefix = rf"- \[#{ticket.number}\]\({re.escape(ticket.url)}\) left as is"
        row = re.compile(
            prefix + r"(?: for (C[1-9][0-9]*(?:, C[1-9][0-9]*)*)) in `(idea_[1-9][0-9]*\.md)`\."
        )
        decisions: set[str] = set()
        same_idea = False
        for line in details.splitlines():
            if match := row.fullmatch(line):
                decisions.update(match[1].split(", ") if match[1] else ())
                same_idea |= match[2] == idea
        return decisions, same_idea

    @staticmethod
    def left_as_is_row(ticket: Ticket, idea: str, decisions: Sequence[str]) -> str:
        affected = f" for {', '.join(decisions)}" if decisions else ""
        return f"- [#{ticket.number}]({ticket.url}) left as is{affected} in `{idea}`."

    @staticmethod
    def m_row(
        reference: str, title: str, issue_type: str, builds_on: Sequence[int], ids: Sequence[str]
    ) -> str:
        builds = ", ".join(f"#{number}" for number in builds_on) or "—"
        carries = ", ".join(ids) or "—"
        return (
            f"| {reference} | {Sections.table_cell(title)} | {issue_type} | {builds} | {carries} |"
        )
