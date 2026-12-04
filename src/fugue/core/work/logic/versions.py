"""The versions of an M's logic, and the answer that carries them."""

import re

from pydantic import BaseModel, ConfigDict

from fugue.core.agents import Template


class Version(BaseModel):
    """One version of the logic: its number, its name, and the text of its file."""

    model_config = ConfigDict(frozen=True)

    number: int
    name: str
    text: str

    @property
    def file(self) -> str:
        """The name of the artifact the version is attached as."""
        return f"logic_{self.number}.md"


class Analysis(BaseModel):
    """What the analysis agent returns: the Analysis section for the ticket, and the versions."""

    model_config = ConfigDict(frozen=True)

    section: str
    versions: tuple[Version, ...]


class VersionAnswer:
    """Reads the analysis agent's answer: the Analysis section, then each version under a
    `## Logic <n>: <name>` line, its own sections one level lower than in its file.

        analysis = VersionAnswer.parse(answer)
        problems = VersionAnswer.problems(answer, first=3, template=version_template)
    """

    HEADING = re.compile(r"^##\s+Logic\s+(\d+):\s*(.*\S)\s*$")
    FENCE = re.compile(r"^\s*(```|~~~)")
    FILE = re.compile(r"^logic_(\d+)\.md$")
    TITLE = re.compile(r"^#[ \t]+Logic[ \t]+\d+:[ \t]*(.*\S)\s*$", re.MULTILINE)
    MOST = 4
    """The most versions an answer may hold."""

    @classmethod
    def parse(cls, answer: str) -> Analysis:
        """The Analysis section (without its heading) and the versions, each as the text of its
        file: its heading and its sections one level up."""
        lines = answer.strip().splitlines()
        starts = cls._starts(lines)
        head = lines[: starts[0][0]] if starts else lines
        if head and re.match(r"^##\s+Analysis\s*$", head[0]):
            head = head[1:]
        versions: list[Version] = []
        for at, (start, number, name) in enumerate(starts):
            end = starts[at + 1][0] if at + 1 < len(starts) else len(lines)
            versions.append(
                Version(
                    number=number,
                    name=name,
                    text=cls._promote(lines[start:end]).strip("\n") + "\n",
                )
            )
        return Analysis(section="\n".join(head).strip("\n"), versions=tuple(versions))

    @classmethod
    def problems(cls, answer: str, *, first: int, template: Template) -> list[str]:
        """What is wrong with the answer beyond its template: the versions' number and count, a
        version that lacks a section of the version template, and a version the comparison does
        not name."""
        analysis = cls.parse(answer)
        found: list[str] = []
        if not analysis.versions:
            return ["there is no version: write each as `## Logic <n>: <name>`"]
        if len(analysis.versions) > cls.MOST:
            found.append(f"there are {len(analysis.versions)} versions: write at most {cls.MOST}")
        numbers = [version.number for version in analysis.versions]
        wanted = list(range(first, first + len(numbers)))
        if numbers != wanted:
            found.append(
                f"the versions are numbered {numbers} and must be numbered {wanted}, in order"
            )
        for version in analysis.versions:
            for problem in template.missing(version.text):
                found.append(f"{version.file}: {problem}")
            if f"logic_{version.number}.md" not in analysis.section:
                found.append(f"the comparison does not name `{version.file}`")
        return found

    @classmethod
    def attached(cls, number: int, text: str) -> Version:
        """The version in an attached file, named by its `# Logic <n>: <name>` line, or by the
        file's name when it has none."""
        title = cls.TITLE.search(text)
        name = title.group(1) if title else f"logic_{number}.md"
        return Version(number=number, name=name, text=text)

    @classmethod
    def next_number(cls, names: list[str]) -> int:
        """The number after the highest `logic_<n>.md` among the artifact names."""
        numbers = [int(m.group(1)) for name in names if (m := cls.FILE.match(name))]
        return max(numbers, default=0) + 1

    @classmethod
    def recommended(cls, section: str) -> int | None:
        """The number of the version the Analysis recommends, from its Recommendation, or None."""
        found = re.search(r"###\s+Recommendation\s*\n(.*)", section, re.DOTALL | re.IGNORECASE)
        match = re.search(r"logic_(\d+)\.md", found.group(1)) if found else None
        return int(match.group(1)) if match else None

    @classmethod
    def _starts(cls, lines: list[str]) -> list[tuple[int, int, str]]:
        found: list[tuple[int, int, str]] = []
        fenced = False
        for number, line in enumerate(lines):
            if cls.FENCE.match(line):
                fenced = not fenced
            elif not fenced and (match := cls.HEADING.match(line)):
                found.append((number, int(match.group(1)), match.group(2)))
        return found

    @classmethod
    def _promote(cls, lines: list[str]) -> str:
        """The lines with every heading one level up, and the fenced blocks left as they are."""
        out: list[str] = []
        fenced = False
        for line in lines:
            if cls.FENCE.match(line):
                fenced = not fenced
            elif not fenced and re.match(r"^##+\s", line):
                line = line[1:]
            out.append(line)
        return "\n".join(out)
