"""The unit tickets the Delegator proposes."""

import re
from collections.abc import Callable, Sequence

from pydantic import BaseModel, ConfigDict

from fugue.core.agents import Template
from fugue.core.work.size import UNIT_SIZES

UNIT_TYPES = ("Task", "Test", "Documentation")
"""The issue types of a unit."""


class UnitProposal(BaseModel):
    """One unit the Delegator proposes: what it is and the body of its ticket. `depends_on` are
    the numbers of the units in the same list that must be built first."""

    model_config = ConfigDict(frozen=True)

    number: int
    title: str
    type: str
    size: str
    component: str
    depends_on: tuple[int, ...] = ()
    body: str

    @property
    def depends(self) -> str:
        """What it depends on, as a person reads it."""
        return ", ".join(str(n) for n in self.depends_on) or "none"


class UnitList:
    """Reads the Delegator's answer, a block for each unit, and says what is wrong with it.

        units = UnitList.parse(answer)
        problems = UnitList.problems(answer, ...)

    A block starts with `=== Unit <n> ===`, then the lines Title, Type, Size, Component and
    Depends on, then a line `---`, then the unit's ticket.
    """

    START = re.compile(r"^=== Unit (\d+) ===\s*$")
    FIELD = re.compile(r"^(Title|Type|Size|Component|Depends on):\s*(.*?)\s*$", re.IGNORECASE)
    MOST = 20
    """The most units an answer may hold: more means the M is too big for one run."""

    @classmethod
    def parse(cls, answer: str) -> tuple[UnitProposal, ...]:
        """The units in the answer. A block that cannot be read is left out, and `problems` says
        why."""
        units: list[UnitProposal] = []
        for number, header, body in cls._blocks(answer):
            title = header.get("title", "")
            if not title:
                continue
            depends = tuple(int(n) for n in re.findall(r"\d+", header.get("depends on", "")))
            units.append(
                UnitProposal(
                    number=number,
                    title=title,
                    type=header.get("type", ""),
                    size=header.get("size", "").upper(),
                    component=header.get("component", ""),
                    depends_on=depends,
                    body=body,
                )
            )
        return tuple(units)

    @classmethod
    def problems(
        cls,
        answer: str,
        *,
        parent: int,
        constraints: int,
        components: Sequence[str],
        template: Callable[[str], Template],
    ) -> list[str]:
        """What is wrong with the answer: the blocks, their numbers, each field, the order of the
        dependencies, and each ticket's template and the constraints it cites. `template` gives
        the template of an issue type."""
        blocks = list(cls._blocks(answer))
        if not blocks:
            return ["there is no unit: start each with `=== Unit <n> ===`"]
        found: list[str] = []
        if len(blocks) > cls.MOST:
            found.append(f"there are {len(blocks)} units: write at most {cls.MOST}")
        numbers = [number for number, _, _ in blocks]
        if numbers != list(range(1, len(blocks) + 1)):
            found.append(
                f"the units are numbered {numbers} and must be numbered 1 to {len(blocks)}"
            )
        for number, header, body in blocks:
            found += [
                f"unit {number}: {problem}"
                for problem in cls._unit(
                    number, header, body, parent, constraints, components, template
                )
            ]
        return found

    @classmethod
    def _unit(
        cls,
        number: int,
        header: dict[str, str],
        body: str,
        parent: int,
        constraints: int,
        components: Sequence[str],
        template: Callable[[str], Template],
    ) -> list[str]:
        found: list[str] = []
        for key in ("title", "type", "size", "component", "depends on"):
            if not header.get(key):
                found.append(f"the line `{key.title()}:` is missing")
        kind = header.get("type", "")
        if kind and kind not in UNIT_TYPES:
            found.append(f"the type is {kind!r}: use {', '.join(UNIT_TYPES)}")
        size = header.get("size", "").upper()
        if size and size not in {s.value for s in UNIT_SIZES}:
            found.append(f"the size is {size!r}: a unit is XS or S")
        component = header.get("component", "")
        if components and component and component not in components:
            found.append(f"the component is {component!r}: use one of {', '.join(components)}")
        depends = header.get("depends on", "")
        if depends and depends.casefold() != "none":
            for needed in (int(n) for n in re.findall(r"\d+", depends)):
                if needed >= number:
                    found.append(f"it depends on unit {needed}, which does not come before it")
        if kind in UNIT_TYPES:
            found += [f"the ticket {p}" for p in template(kind).missing(body)]
            found += cls._constraints(body, parent, constraints)
        return found

    @classmethod
    def _constraints(cls, body: str, parent: int, constraints: int) -> list[str]:
        """The constraints a unit cites: its section names the M, and each number exists."""
        heading = re.search(rf"^##\s+Agreed in #{parent}\s*$(.*?)(?=^##\s|\Z)", body, re.M | re.S)
        if heading is None:
            return [f"has no section `Agreed in #{parent}`"]
        cited = [int(n) for n in re.findall(r"\bC(\d+)\b", heading.group(1))]
        if not cited:
            return ["cites no constraint as `C<n>`"]
        return [
            f"cites C{n}, but the Solution has {constraints} constraints"
            for n in cited
            if not 1 <= n <= constraints
        ]

    @classmethod
    def _blocks(cls, answer: str) -> list[tuple[int, dict[str, str], str]]:
        lines = answer.strip().splitlines()
        starts = [
            (index, int(match.group(1)))
            for index, line in enumerate(lines)
            if (match := cls.START.match(line))
        ]
        found: list[tuple[int, dict[str, str], str]] = []
        for at, (start, number) in enumerate(starts):
            end = starts[at + 1][0] if at + 1 < len(starts) else len(lines)
            block = lines[start + 1 : end]
            header: dict[str, str] = {}
            rest: list[str] = []
            for index, line in enumerate(block):
                if line.strip() == "---":
                    rest = block[index + 1 :]
                    break
                field = cls.FIELD.match(line)
                if field:
                    header[field.group(1).casefold()] = field.group(2)
            found.append((number, header, "\n".join(rest).strip("\n") + "\n"))
        return found
