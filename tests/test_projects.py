import asyncio
from unittest.mock import MagicMock, patch

from fugue.core.github import Github
from fugue.core.github.projects import Projects
from fugue.models import ProjectField, ProjectItem


def test_item_url_matches_repository_in_any_case() -> None:
    github = MagicMock(spec=Github)
    github.repository = MagicMock()
    github.repository.owner = "folt-cli"
    github.repository.name = "Fugue"
    projects = Projects(github)
    matching = ProjectItem(
        id=1,
        kind="issue",
        number=42,
        title="Ticket",
        url="https://github.com/Folt-CLI/fugue/issues/42",
    )
    other = matching.model_copy(
        update={"id": 2, "url": "https://github.com/Folt-CLI/other/issues/42"}
    )
    status = ProjectField(id=1, name="Status", type="single_select")

    with (
        patch.object(projects, "fields", return_value=[status]),
        patch.object(projects, "_items_page", return_value=([other, matching], None)),
    ):
        assert asyncio.run(projects.item(42, 2, columns=["Status"])) is matching

    assert projects._is_here(matching.model_copy(update={"url": ""}))
