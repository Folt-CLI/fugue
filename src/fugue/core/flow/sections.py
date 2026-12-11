"""The sections of a ticket body: the parts under a `## Heading`."""

import re


class Sections:
    """Reads and replaces the sections of a ticket body.

        text = Sections.get(body, "Details")
        body = Sections.put(body, "Details", "_Pending._")

    A section runs from its `## Name` line to the next `## ` line or the end of the body. The
    lines of a fenced block are never taken for a heading."""

    @staticmethod
    def table_cell(text: str) -> str:
        """Fit text on one line and escape Markdown table delimiters."""
        return re.sub(r"\s+", " ", text).strip().replace("\\", "\\\\").replace("|", "\\|")

    @classmethod
    def get(cls, body: str, name: str) -> str | None:
        """The text under the heading, without surrounding blank lines, or None if the body has
        no such section."""
        found = cls._find(body.splitlines(keepends=True), name)
        if found is None:
            return None
        lines, start, end = found
        return "".join(lines[start + 1 : end]).strip("\n")

    @classmethod
    def count(cls, body: str, name: str) -> int:
        """Count sections with this heading, ignoring fenced blocks."""
        lines = body.splitlines(keepends=True)
        count = 0
        while (found := cls._find(lines, name)) is not None:
            count += 1
            lines = lines[found[2] :]
        return count

    @classmethod
    def put(cls, body: str, name: str, text: str) -> str:
        """The body with the section's text replaced. A section the body lacks is added at the
        end."""
        lines = body.splitlines(keepends=True)
        found = cls._find(lines, name)
        block = f"## {name}\n\n{text.strip(chr(10))}\n\n"
        if found is None:
            return body.rstrip("\n") + "\n\n" + block.rstrip("\n") + "\n"
        _, start, end = found
        after = "".join(lines[end:])
        return (
            "".join(lines[:start]) + block + after
            if after
            else ("".join(lines[:start]) + block.rstrip("\n") + "\n")
        )

    @classmethod
    def _find(cls, lines: list[str], name: str) -> tuple[list[str], int, int] | None:
        start: int | None = None
        fenced = False
        for number, line in enumerate(lines):
            if re.match(r"^\s*(```|~~~)", line):
                fenced = not fenced
                continue
            if fenced:
                continue
            heading = re.match(r"^##\s+(.*\S)\s*$", line)
            if heading is None:
                continue
            if start is not None:
                return lines, start, number
            if heading.group(1).casefold() == name.casefold():
                start = number
        return (lines, start, len(lines)) if start is not None else None
