"""The Decisions table in a unit ticket's Details: each decision an agent raised, pending or
answered."""

from pydantic import BaseModel, ConfigDict

from fugue.core.flow.sections import Sections
from fugue.core.github import Github
from fugue.core.work.unit.decision import Decision
from fugue.errors import FlowError
from fugue.models import Ticket


class RecordedDecision(BaseModel):
    """A decision and the number of its row in the table."""

    model_config = ConfigDict(frozen=True)

    row: int
    decision: Decision


class DecisionTable:
    """Writes and reads the table. A failed write is never hidden: the error reaches the caller,
    because a decision that is not on the ticket must not be asked.

        table = DecisionTable(github)
        recorded = await table.write_pending(unit, decision)
        await table.answer(unit, recorded, "Disk", recommended=True)
        open_ones = await table.pending(unit)
    """

    LABEL = "**Decisions**"
    HEADER = "| # | Question | Choices | Recommended | Constraint | Status | Answer | Block |"
    RULE = "| --- | --- | --- | --- | --- | --- | --- | --- |"
    PENDING = "Pending"
    RECOMMENDED = "Answered (recommended)"
    NOT_RECOMMENDED = "Answered (not recommended)"
    EMPTY = ("_Pending._", "_Not applicable._")
    BREAK = "<br>"
    STATUS = 5
    ANSWER = 6
    COLUMNS = 8

    def __init__(self, github: Github) -> None:
        self._github = github

    async def write_pending(self, number: int, decision: Decision) -> RecordedDecision:
        """Add the decision to the ticket's table as `Pending`, creating the table if needed."""
        ticket = await self._github.issue.get(number)
        row = self._next_row(ticket.body)
        body = self._add_row(ticket.body, row, decision)
        await self._github.issue.edit(number, body=body)
        return RecordedDecision(row=row, decision=decision)

    async def answer(
        self, number: int, recorded: RecordedDecision, answer: str, recommended: bool
    ) -> Ticket:
        """Fill in the answer of the row and whether it was the recommendation."""
        ticket = await self._github.issue.get(number)
        lines = ticket.body.split("\n")
        for index in self._rows(ticket.body):
            cells = self._cells(lines[index])
            if cells[0].strip() != str(recorded.row):
                continue
            status = self.RECOMMENDED if recommended else self.NOT_RECOMMENDED
            cells[self.STATUS] = f" {status} "
            cells[self.ANSWER] = f" {self._encode(answer)} "
            lines[index] = "|" + "|".join(cells) + "|"
            return await self._github.issue.edit(number, body="\n".join(lines))
        raise FlowError(f"row {recorded.row} of the Decisions table is not on #{number}")

    async def pending(self, number: int) -> list[RecordedDecision]:
        """The rows still `Pending`, oldest first."""
        ticket = await self._github.issue.get(number)
        lines = ticket.body.split("\n")
        found: list[RecordedDecision] = []
        for index in self._rows(ticket.body):
            cells = [self._unpad(cell) for cell in self._cells(lines[index])]
            if len(cells) != self.COLUMNS or cells[self.STATUS] != self.PENDING:
                continue
            if not cells[0].isdigit():
                continue
            _, question, choices, recommended, constraint, _, _, block = cells
            choice, *rest = self._split(recommended, self.BREAK)
            reason = self.BREAK.join(rest)
            found.append(
                RecordedDecision(
                    row=int(cells[0]),
                    decision=Decision.make(
                        self._decode(question),
                        tuple(self._decode(item) for item in self._split(choices, self.BREAK)),
                        self._decode(choice) or None,
                        self._decode(reason),
                        int(constraint[1:]) if constraint[1:].isdigit() else None,
                        self._decode(block),
                    ),
                )
            )
        return found

    @classmethod
    def _add_row(cls, body: str, row: int, decision: Decision) -> str:
        line_break = "\\n"
        recommended = cls._encode(decision.recommended or "", line_break)
        reason = cls._encode(decision.reason, line_break)
        cells = [
            str(row),
            cls._encode(decision.question),
            cls.BREAK.join(cls._encode(item, line_break) for item in decision.choices),
            f"{recommended}{cls.BREAK}{reason}",
            "" if decision.constraint is None else f"C{decision.constraint}",
            cls.PENDING,
            "",
            cls._encode(decision.body) if decision.malformed else "",
        ]
        line = "| " + " | ".join(cells) + " |"
        details = Sections.get(body, "Details")
        if details is None or details.strip() in cls.EMPTY:
            return Sections.put(body, "Details", f"{cls.LABEL}\n\n{cls.HEADER}\n{cls.RULE}\n{line}")
        lines = details.splitlines()
        if cls.HEADER in lines:
            at = lines.index(cls.HEADER) + 1
            while at < len(lines) and lines[at].startswith("|"):
                at += 1
            lines.insert(at, line)
            return Sections.put(body, "Details", "\n".join(lines))
        text = f"{details}\n\n{cls.LABEL}\n\n{cls.HEADER}\n{cls.RULE}\n{line}"
        return Sections.put(body, "Details", text)

    @classmethod
    def _rows(cls, body: str) -> list[int]:
        """The indexes of the lines that are rows of the table, in order."""
        lines = body.split("\n")
        if cls.HEADER not in lines:
            return []
        at = lines.index(cls.HEADER) + 2
        rows: list[int] = []
        while at < len(lines) and lines[at].startswith("|"):
            rows.append(at)
            at += 1
        return rows

    @classmethod
    def _next_row(cls, body: str) -> int:
        lines = body.split("\n")
        numbers = [cls._cells(lines[index])[0].strip() for index in cls._rows(body)]
        return max((int(number) for number in numbers if number.isdigit()), default=0) + 1

    @classmethod
    def _cells(cls, line: str) -> list[str]:
        """The raw cells of a row, with the padding the row has."""
        cells = cls._split(line.strip()[1:], "|")
        return cells[:-1] if cells and not cells[-1].strip() else cells

    @staticmethod
    def _unpad(cell: str) -> str:
        """The cell without the one space of padding on each side."""
        return cell.removeprefix(" ").removesuffix(" ")

    @staticmethod
    def _split(text: str, separator: str) -> list[str]:
        """Split on the separator where a backslash does not escape it."""
        parts: list[str] = []
        start = at = 0
        while at < len(text):
            if text[at] == "\\":
                at += 2
            elif text.startswith(separator, at):
                parts.append(text[start:at])
                at += len(separator)
                start = at
            else:
                at += 1
        parts.append(text[start:])
        return parts

    @classmethod
    def _encode(cls, text: str, newline: str = BREAK) -> str:
        """Fit text in a table cell: escape `\\`, `|` and a literal `<br>`, and put line breaks
        in as `newline`."""
        text = text.replace("\r\n", "\n").replace("\\", "\\\\").replace("|", "\\|")
        return text.replace(cls.BREAK, "\\" + cls.BREAK).replace("\n", newline)

    @classmethod
    def _decode(cls, text: str) -> str:
        """The text a cell was made from."""
        out: list[str] = []
        at = 0
        while at < len(text):
            if text[at] == "\\" and at + 1 < len(text):
                out.append("\n" if text[at + 1] == "n" else text[at + 1])
                at += 2
            elif text.startswith(cls.BREAK, at):
                out.append("\n")
                at += len(cls.BREAK)
            else:
                out.append(text[at])
                at += 1
        return "".join(out)
