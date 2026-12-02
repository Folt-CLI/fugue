"""Record a question the developer answered in the M ticket's Details."""

import re

from fugue.core.flow.actions.action import Action
from fugue.core.flow.sections import Sections
from fugue.core.reporting import Message
from fugue.errors import GitHubError


class RecordAnswer(Action):
    HEADER = "| Question | Answer |"
    RULE = "| --- | --- |"
    LABEL = "**Questions and answers**"
    PENDING = "_Pending._"

    async def perform(self, number: int, question: str, answer: str) -> None:
        """Add a row to the Questions and answers table in the ticket's Details section, so the
        reason a version looks the way it does stays on the ticket. A failure is a warning: the
        answer has reached the agent already and the run goes on."""
        try:
            ticket = await self.github.issue.get(number)
            body = self.add_row(ticket.body, question, answer)
            if body != ticket.body:
                await self.github.issue.edit(number, body=body)
        except GitHubError as error:
            await self.reporter.report(
                Message(
                    text=f"The answer to “{question}” was not recorded on #{number}: {error}",
                    level="warning",
                )
            )

    @classmethod
    def add_row(cls, body: str, question: str, answer: str) -> str:
        """The body with the question and answer as a new row of the table in Details."""
        row = f"| {cls._cell(question)} | {cls._cell(answer)} |"
        details = Sections.get(body, "Details")
        if details is None or details.strip() == cls.PENDING:
            text = f"{cls.LABEL}\n\n{cls.HEADER}\n{cls.RULE}\n{row}"
            return Sections.put(body, "Details", text)
        lines = details.splitlines()
        if cls.HEADER in lines:
            at = lines.index(cls.HEADER) + 1
            while at < len(lines) and lines[at].startswith("|"):
                at += 1
            lines.insert(at, row)
            return Sections.put(body, "Details", "\n".join(lines))
        text = f"{details}\n\n{cls.LABEL}\n\n{cls.HEADER}\n{cls.RULE}\n{row}"
        return Sections.put(body, "Details", text)

    @staticmethod
    def _cell(text: str) -> str:
        """Text for one table cell: one line, with the bar escaped."""
        return re.sub(r"\s+", " ", text).strip().replace("|", "\\|")
