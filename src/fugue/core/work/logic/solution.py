"""The Solution section of an M ticket, written from the version the developer accepted."""

import re
from datetime import date

from fugue.core.work.logic.versions import Version


class Solution:
    """Builds the text of the Solution from an accepted version.

        text = Solution.build(version, "the developer", date.today())

    The Solution holds the flow, the rules, the edge and failure cases and the constraints of the
    version, with the constraints as one numbered list, because the units cite a constraint by its
    number. The version's cost stays in its file: it was for choosing.
    """

    KEPT = ("Flow", "Rules", "Edge and failure cases", "Constraints")
    FENCE = re.compile(r"^\s*(```|~~~)")

    @classmethod
    def build(cls, version: Version, who: str, on: date) -> str:
        sections = cls.sections(version.text)
        parts = [f"**Selected:** `{version.file}` by {who} on {on.isoformat()}: {version.name}."]
        for name in cls.KEPT:
            text = sections.get(name.casefold())
            if text is None:
                continue
            body = cls.numbered(text) if name == "Constraints" else text
            parts.append(f"### {name}\n\n{body.strip(chr(10))}")
        return "\n\n".join(parts)

    @classmethod
    def sections(cls, text: str) -> dict[str, str]:
        """The `## ` sections of a version's file, by lowercase name, outside fenced blocks."""
        found: dict[str, list[str]] = {}
        current: list[str] | None = None
        fenced = False
        for line in text.splitlines():
            if cls.FENCE.match(line):
                fenced = not fenced
            heading = None if fenced else re.match(r"^##\s+(.*\S)\s*$", line)
            if heading:
                current = found.setdefault(heading.group(1).casefold(), [])
            elif current is not None:
                current.append(line)
        return {name: "\n".join(lines).strip("\n") for name, lines in found.items()}

    @staticmethod
    def numbered(text: str) -> str:
        """The list as one numbered list: each item starts a new number whatever mark it had, and
        the lines that continue an item stay with it."""
        items: list[list[str]] = []
        for line in text.splitlines():
            mark = re.match(r"^\s*(?:\d+[.)]|[-*])\s+(.*)$", line)
            if mark:
                items.append([mark.group(1)])
            elif items and line.strip():
                items[-1].append(line.strip())
        return "\n".join(f"{n}. {' '.join(item)}" for n, item in enumerate(items, 1))
