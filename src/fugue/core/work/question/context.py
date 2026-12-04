"""Read the durable material that opens a Question conversation."""

import re
from asyncio import gather
from typing import ClassVar, Self
from urllib.parse import urlsplit

from githubkit.exception import RequestError
from pydantic import BaseModel

from fugue.core.github import Github
from fugue.core.work.config import WorkConfig
from fugue.core.work.question.idea import IdeaFiles
from fugue.core.work.route import Route
from fugue.errors import GitHubError
from fugue.models import Artifact, Ticket


class QuestionMTicket(BaseModel):
    ticket: Ticket
    status: str | None = None
    status_error: str | None = None

    @classmethod
    async def read(cls, github: Github, status_field: str, ticket: Ticket) -> Self:
        project = github.config.project
        path = urlsplit(ticket.url).path
        if project is None or not path.casefold().startswith(f"/{github.slug.casefold()}/issues/"):
            return cls(ticket=ticket)
        try:
            item = await github.project.item(ticket.number, project, columns=(status_field,))
        except (GitHubError, RequestError) as error:
            return cls(ticket=ticket, status_error=str(error))
        status = next(
            (
                value
                for field, value in item.fields.items()
                if field.casefold() == status_field.casefold()
            ),
            None,
        )
        return cls(ticket=ticket, status=status)


class QuestionContext(BaseModel):
    EXPERIMENT_FILE: ClassVar[re.Pattern[str]] = re.compile(r"experiment_([1-9][0-9]*)\.md")

    question: Ticket
    current_idea: Artifact | None
    experiment_reports: list[Artifact]
    m_tickets: list[QuestionMTicket]
    done_status: str

    @classmethod
    async def read(cls, github: Github, config: WorkConfig, ticket: Ticket) -> Self:
        number = ticket.number
        artifacts, children = await gather(
            github.artifact.list(number), github.issue.sub_issues(number)
        )
        reports = sorted(
            (int(match[1]), artifact.number)
            for artifact in artifacts
            if (match := cls.EXPERIMENT_FILE.fullmatch(artifact.name))
        )
        idea, experiments, m_tickets = await gather(
            IdeaFiles(github.artifact, number).current(artifacts=artifacts),
            gather(*(github.artifact.get(number, report) for _, report in reports)),
            gather(
                *(
                    QuestionMTicket.read(github, config.status_field, child)
                    for child in children
                    if Route.is_logic(child.issue_type)
                )
            ),
        )
        return cls(
            question=ticket,
            current_idea=idea,
            experiment_reports=experiments,
            m_tickets=m_tickets,
            done_status=config.done_status,
        )
