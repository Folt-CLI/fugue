"""Look up a resolver decision in the parent tickets of a delivery."""

import re
from abc import ABC, abstractmethod
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self

from pydantic import BaseModel, ConfigDict

from fugue.core.agents import Access, AgentRunner, Job, Prompts, Role
from fugue.core.agents.claude import ClaudeAdapter
from fugue.core.flow import ParentTickets, Sections
from fugue.core.reporting import Reporter
from fugue.core.work.unit.decision import Decision


class Find(BaseModel):
    model_config = ConfigDict(frozen=True)

    ticket: int
    answer: str
    choice: str | None
    quote: str

    @classmethod
    def parse(cls, message: str, decision: Decision, parents: ParentTickets) -> Self | None:
        lines = message.splitlines(keepends=True)
        headings = [
            (index, match[1].casefold())
            for index, line in enumerate(Sections.without_fences(lines))
            if (
                match := re.fullmatch(r"##\s+(Found in a parent|Not found)\s*", line, re.IGNORECASE)
            )
        ]
        if len(headings) != 1 or headings[0][1] != "found in a parent":
            return None
        block = "".join(lines[headings[0][0] :])
        quote_field = re.search(r"^[ \t]*\*\*Quote:\*\*", block, re.IGNORECASE | re.MULTILINE)
        if quote_field is None:
            return None
        fields = Sections.get(block[: quote_field.end()], "Found in a parent", include_fences=False)
        if fields is None or not fields.endswith(quote_field[0]):
            return None
        ticket = re.fullmatch(r"#(\d+)", Decision._label(fields, "Ticket"))
        answer = Decision._label(fields, "Answer")
        quote = block[quote_field.end() :]
        if quote.startswith("\r\n"):
            quote = quote[2:]
        else:
            quote = quote.removeprefix(" ").removeprefix("\n")
        quote = quote.rstrip("\r\n")
        if ticket is None or not answer or not quote.strip():
            return None
        number = int(ticket[1])
        if number not in parents.texts or quote not in parents.texts[number]:
            return None
        choice = None
        if re.fullmatch(r"[+-]?\d+", answer):
            index = int(answer)
            if not 1 <= index <= len(decision.choices):
                return None
            choice = decision.choices[index - 1]
        return cls(ticket=number, answer=answer, choice=choice, quote=quote)


class Lookup(ABC):
    @abstractmethod
    async def run(
        self, decision: Decision, parents: ParentTickets, attempt: int, reporter: Reporter
    ) -> Find | None:
        """Return an answer supported by an exact quote in a supplied ticket."""


class SdkLookup(Lookup):
    LOOKUP_SECONDS = 1800.0

    def __init__(self, runner: AgentRunner, prompts: Prompts) -> None:
        self._runner = runner
        self._prompts = prompts

    @classmethod
    def default(cls) -> Self:
        return cls(AgentRunner({"claude": ClaudeAdapter()}), Prompts())

    async def run(
        self, decision: Decision, parents: ParentTickets, attempt: int, reporter: Reporter
    ) -> Find | None:
        tickets = [f"# Ticket #{number}\n\n{text}" for number, text in parents.texts.items()]
        with TemporaryDirectory() as directory:
            job = Job(
                role=Role.LOOKUP,
                name="lookup" if attempt == 1 else f"lookup {attempt}",
                instructions=self._prompts.agent(Role.LOOKUP),
                input="\n\n".join([decision.body, *tickets]),
                cwd=Path(directory),
                access=Access.READ_TOOLS,
                timeout=self.LOOKUP_SECONDS,
            )
            return Find.parse(await self._runner.run(job, reporter), decision, parents)
