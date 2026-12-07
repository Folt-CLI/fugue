"""`fugue merge`: deliver an M or a standalone unit."""

import asyncio
import sys
from typing import Annotated

import typer

from fugue.cli.commands.work import in_screen
from fugue.cli.reporter import RichReporter
from fugue.cli.views import Messages, WorkView
from fugue.config import GithubConfig
from fugue.core.github import Github
from fugue.core.work import DeliveryFlow, WorkConfig


def merge(
    ticket: Annotated[int, typer.Argument(help="Ticket number.")],
    headless: Annotated[
        bool,
        typer.Option(
            "--headless",
            envvar="FUGUE_HEADLESS",
            help="Run without the full screen: print progress as lines.",
        ),
    ] = False,
    auto: Annotated[
        bool,
        typer.Option(
            "--auto",
            envvar="FUGUE_WORK_AUTO",
            help="Answer the permission questions (continue with each step) by itself.",
        ),
    ] = False,
    project: Annotated[
        int | None,
        typer.Option(
            "--project",
            "-p",
            help="Project for the ticket's status. Default: GITHUB_PROJECT or `fugue config`.",
        ),
    ] = None,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Show no progress, only the final line.")
    ] = False,
) -> None:
    """Deliver a finished M or standalone unit."""
    messages = Messages()
    with messages.guard():
        config = WorkConfig.load()
        config = config.model_copy(
            update={
                "auto": auto or config.auto,
                "headless": headless or config.headless,
                "quiet": quiet or config.quiet,
            }
        )
        github_config = GithubConfig.load()
        if project is not None:
            github_config = github_config.model_copy(update={"project": project})
        flow = DeliveryFlow(Github(github_config), config)
        if config.headless or config.quiet or not (sys.stdin.isatty() and sys.stdout.isatty()):
            result = asyncio.run(flow.run(ticket, RichReporter(quiet=config.quiet)))
        else:
            result = in_screen(flow, ticket)
    WorkView().result(result.repository, result.ticket.number, result.status)
