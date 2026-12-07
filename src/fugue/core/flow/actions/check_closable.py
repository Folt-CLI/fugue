"""Check that delivery can close its tickets."""

from collections.abc import Sequence

from githubkit.exception import RequestError

from fugue.core.flow.actions.action import Action
from fugue.core.github.projects import Projects
from fugue.errors import FlowError, GitHubError
from fugue.models import ProjectField, Ticket


class CheckClosable(Action):
    PARTS = ("Read the project's fields", "Check the tickets are on the project")

    async def perform(
        self,
        tickets: Sequence[tuple[Ticket, str]],
        *,
        disposition_field: str,
        status_field: str,
        done: str,
    ) -> None:
        """Check the project, required field values and ticket membership without writing."""
        if self.github.config.project is None:
            raise FlowError(
                "No project is set, so delivery cannot close its tickets. "
                "Set one with --project, GITHUB_PROJECT, or `fugue config set github.project N`."
            )

        problems: list[str] = []
        refusal = "Delivery cannot close its tickets: "
        dispositions = tuple(dict.fromkeys(disposition for _, disposition in tickets))
        required = ((disposition_field, dispositions), (status_field, (done,)))
        async with self.part(self.PARTS[0]):
            fields = await self.github.project.fields()
            found: list[tuple[ProjectField, tuple[str, ...]]] = []
            for name, values in required:
                field = next((f for f in fields if f.name.casefold() == name.casefold()), None)
                if field is None:
                    problems.append(f"the project has no field {name!r}")
                else:
                    found.append((field, values))
            if problems:
                raise FlowError(refusal + "; ".join(problems))

            for field, values in found:
                issue_field = await self.github.field.find(field.name)
                for value in values:
                    present = (
                        value in issue_field.options
                        if issue_field is not None
                        else field.option(value) is not None
                    )
                    if not present:
                        problems.append(f"{field.name} has no value {value!r}")
                    elif issue_field is None:
                        try:
                            Projects.encode_value(field, value)
                        except GitHubError as error:
                            problem = str(error)
                            if problem not in problems:
                                problems.append(problem)

        async with self.part(self.PARTS[1]):
            for ticket, _ in tickets:
                reference = self._reference(ticket)
                if not reference.startswith("#"):
                    problems.append(f"{reference} (it is in another repository)")
                    continue
                try:
                    await self.github.project.item(ticket.number, columns=())
                except (GitHubError, RequestError) as error:
                    reason = str(error) or type(error).__name__
                    problems.append(f"{reference} ({reason})")

        if problems:
            raise FlowError(refusal + "; ".join(problems))
