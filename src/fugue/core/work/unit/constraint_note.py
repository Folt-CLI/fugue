"""Add the answer to a decision under the M constraint it changes."""

import re
from datetime import date

from githubkit.exception import RequestError

from fugue.core.flow.sections import Sections
from fugue.core.github import Github
from fugue.core.reporting import Message, Reporter
from fugue.errors import GitHubError
from fugue.models import Ticket


class ConstraintNote:
    """Writes "Changed on <date> during #<unit>: <answer>" below an item of the M's constraints.
    The item's number and text never change, and no item is renumbered.

        wrote = await ConstraintNote(github, reporter).add(unit, parent, 4, answer, date.today())

    A note that cannot be written is a warning that holds the constraint and the answer, so the
    developer can add it by hand. The run goes on."""

    CONSTRAINTS = re.compile(r"(###\s+Constraints\s*\n)(.*?)(?=^###\s|\Z)", re.M | re.S)

    def __init__(self, github: Github, reporter: Reporter) -> None:
        self._github = github
        self._reporter = reporter

    async def add(
        self, unit: int, parent: Ticket | None, constraint: int, answer: str, on: date
    ) -> bool:
        """Whether the note was written under the constraint in the M."""
        if parent is None:
            await self._warn(f"C{constraint} is ignored: #{unit} has no M to change")
            return False
        answer = " ".join(answer.split())
        line = f"   - Changed on {on.isoformat()} during #{unit}: {answer}"
        by_hand = (
            f"Add this under C{constraint} of #{parent.number} by hand: "
            f"Changed on {on.isoformat()} during #{unit}: {answer}"
        )
        try:
            current = await self._github.issue.get(parent.number)
            body = self.with_note(current.body, constraint, line)
            if body is None:
                await self._warn(
                    f"C{constraint} is not in the Solution of #{parent.number}. {by_hand}"
                )
                return False
            await self._github.issue.edit(parent.number, body=body)
        except (GitHubError, RequestError) as error:
            await self._warn(f"#{parent.number} was not changed: {error}. {by_hand}")
            return False
        return True

    @classmethod
    def with_note(cls, body: str, constraint: int, line: str) -> str | None:
        """The body with the line after the last line of the constraint, or None when the
        Solution, its Constraints or the constraint is missing."""
        solution = Sections.get(body, "Solution")
        if solution is None:
            return None
        found = cls.CONSTRAINTS.search(solution)
        if found is None:
            return None
        lines = found.group(2).split("\n")
        start = next(
            (i for i, text in enumerate(lines) if text.startswith(f"{constraint}. ")), None
        )
        if start is None:
            return None
        end = start + 1
        while end < len(lines) and not re.match(r"\d+\. ", lines[end]):
            end += 1
        last = max(i for i in range(start, end) if lines[i].strip())
        lines.insert(last + 1, line)
        text = solution[: found.start(2)] + "\n".join(lines) + solution[found.end(2) :]
        return Sections.put(body, "Solution", text)

    async def _warn(self, text: str) -> None:
        await self._reporter.report(Message(text=text, level="warning"))
