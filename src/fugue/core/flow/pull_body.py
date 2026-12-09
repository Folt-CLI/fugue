"""The pull request of an M or of a unit that stands alone: its title and description."""

import re

from fugue.models import Ticket


class PullBody:
    """The description of an M's pull request. It holds one line for each unit that was pushed,
    under a `## Units` heading, and keeps whatever else was written there.

        body = PullBody.empty(owner, unit)
        body = PullBody.with_unit(body, unit)
    """

    HEADING = "## Units"
    _REFERENCE_OR_KEYWORD = re.compile(
        r"https?://[^/\s]+/[a-z0-9-]+/[a-z0-9_.-]+/issues/[0-9]+\b/?"
        r"(?:[?#][^\s<>()\[\]]*)?"
        r"|[a-z0-9-]+/[a-z0-9_.-]+#[0-9]+\b"
        r"|\b(?P<keyword>close[sd]?|fix(?:es|ed)?|resolve[sd]?)\b",
        re.IGNORECASE,
    )

    @classmethod
    def _neutralise_title(cls, title: str) -> str:
        def break_keyword(match: re.Match[str]) -> str:
            keyword = match.group("keyword")
            if keyword is None:
                return match[0]
            return keyword[0] + "\u200b" + keyword[1:]

        return cls._REFERENCE_OR_KEYWORD.sub(break_keyword, title)

    @classmethod
    def title(cls, owner: Ticket) -> str:
        """`Feature[#5]: <the M's title>`, or `Task[#7]: <the unit's title>` for a unit that
        stands alone."""
        return f"{owner.issue_type}[#{owner.number}]: {cls._neutralise_title(owner.title)}"

    @classmethod
    def empty(cls, owner: Ticket, unit: Ticket) -> str:
        """The description of a new pull request: the unit's list under an M, and a line naming
        the ticket when the unit stands alone."""
        if owner.number == unit.number:
            return f"Delivers #{unit.number}.\n"
        return cls.with_unit(f"{cls.HEADING}\n\n", unit)

    @classmethod
    def with_unit(cls, body: str, unit: Ticket) -> str:
        """The body with the unit listed. A unit already listed is left as it is."""
        if re.search(rf"^- #{unit.number}\b", body, re.MULTILINE):
            return body
        line = f"- #{unit.number} {cls._neutralise_title(unit.title)}"
        if cls.HEADING not in body:
            body = f"{body.rstrip()}\n\n{cls.HEADING}\n\n" if body.strip() else f"{cls.HEADING}\n\n"
        head, _, rest = body.partition(cls.HEADING)
        listed, _, after = rest.partition("\n\n##")
        units = [*listed.strip("\n").splitlines(), line]
        tail = f"\n\n##{after}" if after else "\n"
        return f"{head}{cls.HEADING}\n\n" + "\n".join(units) + tail
