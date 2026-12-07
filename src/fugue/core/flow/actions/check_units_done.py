"""Check that every counted unit of an M is Done."""

from dataclasses import dataclass

from githubkit.exception import RequestError

from fugue.core.flow.actions.action import Action
from fugue.errors import FlowError, GitHubError
from fugue.models import Ticket


@dataclass(frozen=True)
class UnitsCheck:
    counted: tuple[Ticket, ...]
    left_out: tuple[Ticket, ...]


class CheckUnitsDone(Action):
    PARTS = ("Read the units from GitHub", "Read the status of each unit")

    async def perform(self, parent: Ticket, *, field: str, done: str) -> UnitsCheck:
        """Read every unit's Status except for units closed as not planned."""
        async with self.part(self.PARTS[0]) as part:
            units = await self.github.issue.sub_issues(parent.number, limit=None)
            part.detail = f"{len(units)} found"

        counted: list[Ticket] = []
        left_out: list[Ticket] = []
        for unit in units:
            if unit.state == "closed" and unit.state_reason == "not_planned":
                left_out.append(unit)
            else:
                counted.append(unit)

        if not counted:
            raise FlowError(
                f"#{parent.number} has no units to count: an M is delivered only with at least "
                "one unit that is not closed as not planned"
            )
        if self.github.config.project is None:
            raise FlowError(
                f"No project is set, so the status of #{parent.number}'s units cannot be checked. "
                "Set one with --project, GITHUB_PROJECT, or `fugue config set github.project N`."
            )

        not_done: list[str] = []
        async with self.part(self.PARTS[1]) as part:
            for unit in counted:
                reference = self._reference(unit)
                if not reference.startswith("#"):
                    not_done.append(f"{reference} (cannot be read: it is in another repository)")
                    continue
                try:
                    item = await self.github.project.item(unit.number, columns=(field,))
                except (GitHubError, RequestError) as error:
                    reason = str(error) or type(error).__name__
                    not_done.append(f"{reference} (cannot be read: {reason})")
                    continue
                status = next(
                    (
                        value
                        for key, value in item.fields.items()
                        if key.casefold() == field.casefold()
                    ),
                    None,
                )
                if not status or status != done:
                    not_done.append(f"{reference} ({status or 'no status'})")
            part.detail = f"{len(counted) - len(not_done)} of {len(counted)} are {done}"

        if not_done:
            raise FlowError(
                f"#{parent.number} has units that are not {done}: {', '.join(not_done)}"
            )
        return UnitsCheck(counted=tuple(counted), left_out=tuple(left_out))
