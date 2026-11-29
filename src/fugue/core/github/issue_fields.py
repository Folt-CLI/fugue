"""An organisation's issue fields (Disposition, Priority, Component, ...): `github.field`.

They belong to the organisation and show up in a project like its own fields, but GitHub only
lets them be written through the issue, not through the project.
"""

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict

from fugue.core.github.area import Area
from fugue.errors import GitHubError


class IssueField(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    name: str
    data_type: str
    options: tuple[str, ...] = ()


class IssueFields(Area):
    def __init__(self, github: Any) -> None:
        super().__init__(github)
        self._known: Sequence[IssueField] | None = None

    async def list(self) -> Sequence[IssueField]:
        """The issue fields of the repository's organisation. A repository of a person has none."""
        if self._known is None:
            if not (await self._github.repo.info()).owner_is_org:
                self._known = []
            else:
                with self._github.guard(f"issue fields of {self._owner}"):
                    response = await self._client.arequest(
                        "GET", f"/orgs/{self._owner}/issue-fields"
                    )
                self._known = [
                    IssueField(
                        id=field["id"],
                        name=field["name"],
                        data_type=field["data_type"],
                        options=tuple(option["name"] for option in field.get("options") or ()),
                    )
                    for field in response.json()
                ]
        return self._known

    async def find(self, name: str) -> IssueField | None:
        """The issue field with this name (case does not matter), or None when it is not one."""
        return next((f for f in await self.list() if f.name.casefold() == name.casefold()), None)

    async def set(self, number: int, name: str, value: str) -> None:
        """Set an issue field of an issue. A select field takes the name of one of its options,
        and a multi-select field is set to that one option, replacing what it held."""
        field = await self.find(name)
        if field is None:
            raise GitHubError(f"{self._owner} has no issue field {name!r}")
        selects = field.data_type in ("single_select", "multi_select")
        if selects and value not in field.options:
            raise GitHubError(
                f"{field.name} has no option {value!r}. Options: {', '.join(field.options)}"
            )
        with self._github.guard(f"{field.name} of {self._slug}#{number}"):
            await self._client.arequest(
                "POST",
                f"/repos/{self._owner}/{self._name}/issues/{number}/issue-field-values",
                json={
                    "issue_field_values": [
                        {
                            "field_id": field.id,
                            "value": [value] if field.data_type == "multi_select" else value,
                        }
                    ]
                },
            )
