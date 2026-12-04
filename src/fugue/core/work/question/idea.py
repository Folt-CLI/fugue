"""Draft and read the numbered idea files that carry a Question's decisions."""

import re
from collections.abc import Sequence
from typing import Annotated, ClassVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from fugue.core.flow.sections import Sections
from fugue.core.github.artifacts import Artifacts
from fugue.models import Artifact


class IdeaFiles:
    """Read the numbered idea files attached to a Question."""

    FILE: ClassVar[re.Pattern[str]] = re.compile(r"idea_([1-9][0-9]*)\.md")

    def __init__(
        self, artifacts: Artifacts, issue: int, *, repository: tuple[str, str] | None = None
    ) -> None:
        self._artifacts = artifacts
        self._issue = issue
        self._repository = repository

    @classmethod
    def number(cls, idea: Artifact | None) -> int:
        match = cls.FILE.fullmatch(idea.name) if idea else None
        return int(match[1]) if match else 0

    async def list(self, *, artifacts: Sequence[Artifact] | None = None) -> list[Artifact]:
        if artifacts is None:
            artifacts = await self._artifacts.list(self._issue, repository=self._repository)
        return sorted((file for file in artifacts if self.number(file)), key=self.number)

    async def current(self, *, artifacts: Sequence[Artifact] | None = None) -> Artifact | None:
        files = await self.list(artifacts=artifacts)
        if not files:
            return None
        return await self._artifacts.get(self._issue, files[-1].number, repository=self._repository)


def _one_line(text: str) -> str:
    if text.splitlines() != [text]:
        raise ValueError("Use one line per paragraph or list item.")
    return text


type Paragraph = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1), AfterValidator(_one_line)
]
type DecisionId = Annotated[str, StringConstraints(pattern=r"^C[1-9][0-9]*$")]


class NewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Paragraph
    replaces: DecisionId | None = Field(
        default=None, description="The in-force decision this changes, if any."
    )


class IdeaDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    based_on: str | None = Field(description="The current idea filename, or null before any save.")
    idea: list[Paragraph] = Field(min_length=1, description="The idea in one or more paragraphs.")
    changes: Paragraph = Field(description="What changed and why.")
    new_decisions: list[NewDecision] = Field(
        default_factory=list, description="New or changed decisions the developer settled."
    )
    dropped_decisions: list[DecisionId] = Field(default_factory=list)
    learned: list[Paragraph]
    open_points: list[Paragraph]


class RetiredDecision(BaseModel):
    text: str
    replacement: str | None = None


class IdeaDecisions(BaseModel):
    """The current and retired decisions, carried forward in each idea file."""

    IN_FORCE: ClassVar[str] = "Decisions in force"
    RETIRED: ClassVar[str] = "Decisions replaced or dropped"
    ROW: ClassVar[re.Pattern[str]] = re.compile(r"- \*\*(C[1-9][0-9]*)\.\*\* (.+)")
    RETIRED_ROW: ClassVar[re.Pattern[str]] = re.compile(
        r"(?:Replaced by (C[1-9][0-9]*)|Dropped)\. (.+)"
    )

    in_force: dict[str, str] = Field(default_factory=dict)
    retired: dict[str, RetiredDecision] = Field(default_factory=dict)

    @classmethod
    def read(cls, body: str, *, saved: bool) -> "IdeaDecisions":
        if not saved:
            # Questions from the interview already have decisions that their children can cite.
            solution = Sections.get(body, "Solution") or ""
            return cls(
                in_force={
                    match[1]: match[2]
                    for line in solution.splitlines()
                    if (match := cls.ROW.fullmatch(line.rstrip()))
                }
            )

        active_rows = cls._rows(body, cls.IN_FORCE)
        retired_rows = cls._rows(body, cls.RETIRED)
        retired: dict[str, RetiredDecision] = {}
        for decision, row in retired_rows.items():
            match = cls.RETIRED_ROW.fullmatch(row)
            if match is None or decision in active_rows:
                raise ValueError(f"The current idea has an invalid entry for {decision}.")
            retired[decision] = RetiredDecision(text=match[2], replacement=match[1])
        return cls(in_force=active_rows, retired=retired)

    @classmethod
    def _rows(cls, body: str, section: str) -> dict[str, str]:
        text = Sections.get(body, section)
        if text == "None.":
            return {}
        rows: dict[str, str] = {}
        for line in (text or "").splitlines():
            match = cls.ROW.fullmatch(line.rstrip())
            if match is None or match[1] in rows:
                raise ValueError(f"The current idea has an invalid entry under {section}.")
            rows[match[1]] = match[2]
        if not rows:
            raise ValueError(f"The current idea is missing its entries under {section}.")
        return rows

    def apply(self, draft: IdeaDraft) -> "IdeaDecisions":
        active = self.in_force.copy()
        retired = self.retired.copy()
        last = max((int(key[1:]) for key in active.keys() | retired.keys()), default=0)

        def retire(decision: str, replacement: str | None = None) -> None:
            if decision not in self.in_force or decision not in active:
                raise ValueError(
                    f"{decision} is not in force or has already changed in this draft."
                )
            retired[decision] = RetiredDecision(text=active.pop(decision), replacement=replacement)

        for key in draft.dropped_decisions:
            retire(key)
        for index, decision in enumerate(draft.new_decisions, start=last + 1):
            key = f"C{index}"
            if decision.replaces is not None:
                if self.in_force.get(decision.replaces) == decision.text:
                    raise ValueError(f"Keep {decision.replaces} unchanged by omitting it.")
                retire(decision.replaces, key)
            if decision.text in active.values():
                raise ValueError("An identical decision is already in force.")
            active[key] = decision.text
        return IdeaDecisions(in_force=active, retired=retired)

    def render(self, draft: IdeaDraft) -> str:
        active = [f"**{key}.** {text}" for key, text in self.in_force.items()]
        retired = [
            f"**{key}.** {self._retirement(decision)} {decision.text}"
            for key, decision in self.retired.items()
        ]
        sections = (
            ("The idea", draft.idea),
            ("What changed and why", [draft.changes]),
            (self.IN_FORCE, active),
            (self.RETIRED, retired),
            ("What was learned", draft.learned),
            ("What is open", draft.open_points),
        )
        return (
            "\n\n".join(
                f"## {heading}\n\n" + ("\n".join(f"- {line}" for line in lines) or "None.")
                for heading, lines in sections
            )
            + "\n"
        )

    @staticmethod
    def _retirement(decision: RetiredDecision) -> str:
        return f"Replaced by {decision.replacement}." if decision.replacement else "Dropped."
