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

    @staticmethod
    def title(owner: Ticket) -> str:
        """`Feature[#5]: <the M's title>`, or `Task[#7]: <the unit's title>` for a unit that
        stands alone."""
        return f"{owner.issue_type}[#{owner.number}]: {owner.title}"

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
        line = f"- #{unit.number} {unit.title}"
        if re.search(rf"^- #{unit.number}\b", body, re.MULTILINE):
            return body
        if cls.HEADING not in body:
            body = f"{body.rstrip()}\n\n{cls.HEADING}\n\n" if body.strip() else f"{cls.HEADING}\n\n"
        head, _, rest = body.partition(cls.HEADING)
        listed, _, after = rest.partition("\n\n##")
        units = [*listed.strip("\n").splitlines(), line]
        tail = f"\n\n##{after}" if after else "\n"
        return f"{head}{cls.HEADING}\n\n" + "\n".join(units) + tail
