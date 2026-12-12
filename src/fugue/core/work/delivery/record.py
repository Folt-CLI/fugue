"""The settlement record stored in a delivery's merge commit message."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Self

from fugue.core.flow.actions.approve_merge import markdown_text
from fugue.core.work.delivery.answers import AnswerSource, SettledDecision

PATH_UNESCAPES = {r"\\": "\\", r"\n": "\n", r"\r": "\r"}
PATH_ESCAPES = str.maketrans({value: escape for escape, value in PATH_UNESCAPES.items()})


@dataclass(frozen=True)
class DecisionSettlement:
    question: str
    source: AnswerSource
    settled: str
    ticket: int | None = None
    quote: str | None = None


@dataclass(frozen=True)
class SettlementRecord:
    files: tuple[tuple[str, str], ...]
    decisions: tuple[DecisionSettlement, ...]
    skipped: tuple[int, ...]

    HEADING = "Settlement record"

    @classmethod
    def build(
        cls,
        files: tuple[str, ...],
        notes: str,
        answers: Sequence[SettledDecision],
        skipped: tuple[int, ...],
    ) -> Self:
        descriptions = [
            line.strip().removeprefix("- ")
            for line in notes.splitlines()
            if line.lstrip().startswith("- ")
        ]
        return cls(
            files=tuple((path, cls._description(path, descriptions)) for path in files),
            decisions=tuple(
                DecisionSettlement(
                    question=cls._line(answer.question),
                    source=answer.source,
                    settled=cls._line(answer.choice or answer.answer),
                    ticket=answer.ticket,
                    quote=cls._line(answer.quote) if answer.quote is not None else None,
                )
                for answer in answers
            ),
            skipped=skipped,
        )

    @classmethod
    def _description(cls, path: str, descriptions: list[str]) -> str:
        for description in descriptions:
            for prefix in (f"{path}: ", f"`{path}`: "):
                if description.startswith(prefix) and (
                    how := cls._line(description[len(prefix) :])
                ):
                    return how
        return "the resolver gave no description"

    @staticmethod
    def _line(text: str) -> str:
        return " ".join(text.split())

    def render(self) -> str:
        blocks = [self.HEADING]
        blocks.extend(
            f"File: {path.translate(PATH_ESCAPES)}\n  How: {how}" for path, how in self.files
        )
        for decision in self.decisions:
            source = (
                f"ticket #{decision.ticket}"
                if decision.source is AnswerSource.TICKET
                else "the developer"
            )
            block = (
                f"Decision: {decision.question}\n  Answered by: {source}"
                f"\n  Settled: {decision.settled}"
            )
            if decision.source is AnswerSource.TICKET:
                block += f"\n  Quote: {decision.quote}"
            blocks.append(block)
        blocks.extend(f"Skipped parent: #{number}" for number in self.skipped)
        return "\n\n".join(blocks)

    def approval_lines(self) -> list[str]:
        lines = ["**Conflict resolution**", ""]
        lines.extend(f"- {markdown_text(path)} — {markdown_text(how)}" for path, how in self.files)
        for decision in self.decisions:
            question = markdown_text(decision.question)
            settled = markdown_text(decision.settled)
            if decision.source is AnswerSource.TICKET:
                ticket = markdown_text(str(decision.ticket))
                quote = markdown_text(decision.quote or "")
                lines.append(f"- {question} — {settled} — ticket #{ticket}, quote: “{quote}”")
            else:
                lines.append(f"- {question} — {settled} — answered by the developer")
        lines.extend(
            f"- Parent #{markdown_text(str(number))} could not be read" for number in self.skipped
        )
        return lines

    @classmethod
    def parse(cls, message: str) -> Self | None:
        blocks = message.strip("\n").split("\n\n")
        if cls.HEADING not in blocks:
            return None

        files: list[tuple[str, str]] = []
        decisions: list[DecisionSettlement] = []
        skipped: list[int] = []
        for block in blocks[blocks.index(cls.HEADING) + 1 :]:
            if file := re.fullmatch(r"File: (.*)\n  How: (.*)", block):
                path = re.sub(r"\\[\\nr]", lambda escape: PATH_UNESCAPES[escape[0]], file[1])
                files.append((path, file[2]))
            elif ticket := re.fullmatch(
                r"Decision: (.*)\n  Answered by: ticket #(\d+)\n  Settled: (.*)\n  Quote: (.*)",
                block,
            ):
                decisions.append(
                    DecisionSettlement(
                        ticket[1], AnswerSource.TICKET, ticket[3], int(ticket[2]), ticket[4]
                    )
                )
            elif developer := re.fullmatch(
                r"Decision: (.*)\n  Answered by: the developer\n  Settled: (.*)", block
            ):
                decisions.append(
                    DecisionSettlement(developer[1], AnswerSource.DEVELOPER, developer[2])
                )
            elif parent := re.fullmatch(r"Skipped parent: #(\d+)", block):
                skipped.append(int(parent[1]))
            else:
                return None
        return cls(tuple(files), tuple(decisions), tuple(skipped))
