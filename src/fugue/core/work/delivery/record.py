"""The settlement record stored in a delivery's merge commit message."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Self

from fugue.core.flow.actions.approve_merge import markdown_text
from fugue.core.flow.sections import Sections
from fugue.core.gitops import Commits
from fugue.core.work.delivery.answers import AnswerSource, SettledDecision
from fugue.errors import FlowError

PATH_UNESCAPES = {r"\\": "\\", r"\n": "\n", r"\r": "\r"}
PATH_ESCAPES = str.maketrans({value: escape for escape, value in PATH_UNESCAPES.items()})
APPROVAL_PATH_ESCAPES = PATH_ESCAPES | str.maketrans(
    {
        "\v": r"\v",
        "\f": r"\f",
        "\x1c": r"\x1c",
        "\x1d": r"\x1d",
        "\x1e": r"\x1e",
        "\x85": r"\x85",
        "\u2028": r"\u2028",
        "\u2029": r"\u2029",
    }
)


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
        *,
        previous: "SettlementRecord | None" = None,
    ) -> Self:
        descriptions = [
            line.strip().removeprefix("- ")
            for line in notes.splitlines()
            if line.lstrip().startswith("- ")
        ]
        settlements = dict(previous.files) if previous else {}
        for path in files:
            settlements[path] = cls._description(path, descriptions) or settlements.get(
                path, "the resolver gave no description"
            )
        return cls(
            files=tuple(settlements.items()),
            decisions=(previous.decisions if previous else ())
            + tuple(
                DecisionSettlement(
                    question=cls._line(answer.question),
                    source=answer.source,
                    settled=cls._line(answer.choice or answer.answer),
                    ticket=answer.ticket,
                    quote=cls._line(answer.quote) if answer.quote is not None else None,
                )
                for answer in answers
            ),
            skipped=tuple(dict.fromkeys((*(previous.skipped if previous else ()), *skipped))),
        )

    @classmethod
    def _description(cls, path: str, descriptions: list[str]) -> str | None:
        for description in descriptions:
            for prefix in (f"{path}: ", f"`{path}`: "):
                if description.startswith(prefix) and (
                    how := cls._line(description[len(prefix) :])
                ):
                    return how
        return None

    @classmethod
    async def unpublished(
        cls, commits: Commits, sha: str, branch: str, *, include_head: bool = False
    ) -> list[tuple[str, Self]]:
        records = []
        for prior in await commits.unpublished_merges(sha, branch, include_head=include_head):
            message = await commits.message(prior)
            record = cls.parse(message)
            if record is not None:
                records.append((prior, record))
            elif cls.has_heading(message):
                raise FlowError(
                    f"The earlier merge commit {prior[:7]} has an unreadable settlement record"
                )
        return records

    def followed_by(self, later: Self) -> Self:
        decisions = later.decisions
        if decisions[: len(self.decisions)] != self.decisions:
            decisions = self.decisions + decisions
        return type(self)(
            tuple((dict(self.files) | dict(later.files)).items()),
            decisions,
            tuple(dict.fromkeys((*self.skipped, *later.skipped))),
        )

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
        lines.extend(
            f"- {markdown_text(path.translate(APPROVAL_PATH_ESCAPES))} — {markdown_text(how)}"
            for path, how in self.files
        )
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
    def has_heading(cls, message: str) -> bool:
        return cls.HEADING in Sections.without_fences(message.split("\n"))

    @classmethod
    def parse(cls, message: str) -> Self | None:
        lines = message.strip("\n").split("\n")
        for heading, line in enumerate(Sections.without_fences(lines)):
            if (
                line == cls.HEADING
                and (heading == 0 or not lines[heading - 1])
                and (heading == len(lines) - 1 or not lines[heading + 1])
            ):
                break
        else:
            return None

        body = "\n".join(lines[heading + 2 :])
        files: list[tuple[str, str]] = []
        decisions: list[DecisionSettlement] = []
        skipped: list[int] = []
        for block in body.split("\n\n") if body else ():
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
