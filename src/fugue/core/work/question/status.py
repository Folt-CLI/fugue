"""Move a Question's Status as its run makes progress."""

from asyncio import CancelledError, gather
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from githubkit.exception import RequestError

from fugue.core.flow import MoveStatus
from fugue.core.github import Github
from fugue.core.reporting import Message, Reporter
from fugue.core.work.config import WorkConfig
from fugue.core.work.question.context import QuestionContext
from fugue.core.work.question.idea import IdeaFiles
from fugue.core.work.route import Route
from fugue.errors import GitHubError


class QuestionStatus:
    def __init__(self, github: Github, config: WorkConfig, reporter: Reporter) -> None:
        self._github = github
        self._config = config
        self._reporter = reporter

    @asynccontextmanager
    async def during_conversation(self, context: QuestionContext) -> AsyncIterator[None]:
        number = context.question.number
        config = self._config
        moved = False
        try:
            moved = await self._move(number, (config.todo_status,), config.analysis_status)
        except (GitHubError, RequestError) as error:
            await self._warn(number, error)

        try:
            yield
        except CancelledError:
            moved = False
            raise
        finally:
            if moved:
                await self._restore_if_empty(context)

    async def first_m_created(self, number: int) -> None:
        config = self._config
        await self._move(number, (config.todo_status, config.analysis_status), config.ready_status)

    async def _restore_if_empty(self, context: QuestionContext) -> None:
        number = context.question.number
        try:
            ideas, children = await gather(
                IdeaFiles(self._github.artifact, number).list(),
                self._github.issue.sub_issues(number),
            )
            if ideas and IdeaFiles.number(ideas[-1]) > IdeaFiles.number(context.current_idea):
                return
            previous = {child.ticket.url for child in context.m_tickets}
            if any(
                Route.is_logic(child.issue_type) and child.url not in previous for child in children
            ):
                return
            config = self._config
            await self._move(number, (config.analysis_status,), config.todo_status)
        except (GitHubError, RequestError) as error:
            await self._warn(number, error)

    async def _move(self, number: int, allowed: tuple[str, ...], to: str) -> bool:
        if self._github.config.project is None:
            return False
        field = self._config.status_field
        item = await self._github.project.item(number, columns=(field,))
        status = next(
            (value for name, value in item.fields.items() if name.casefold() == field.casefold()),
            "",
        ).casefold()
        if status == to.casefold() or all(status != value.casefold() for value in allowed):
            return False
        change = await MoveStatus(self._github, self._reporter).perform(number, field=field, to=to)
        return change is not None and change.value.casefold() == to.casefold()

    async def _warn(self, number: int, error: Exception) -> None:
        await self._reporter.report(
            Message(text=f"The status of #{number} was not moved: {error}", level="warning")
        )
