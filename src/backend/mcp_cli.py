"""Stdio MCP CLI bridge (`fugue-mcp`) for external orchestrators.

Connects over loopback HTTP to the running `fugue-web` daemon so every run launched or steered
by an external orchestrator appears live in the browser UI, or runs in `--direct` standalone mode.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Annotated

import typer

from backend.app import default_db_path
from backend.database import WebStore
from backend.event_bus import EventBus
from backend.github_global import GlobalGithubService
from backend.mcp_server import (
    DEFAULT_MCP_ACTOR,
    DirectControlPlane,
    HttpControlPlane,
    create_fugue_mcp_server,
)
from backend.security import is_loopback_origin
from backend.session_manager import SessionManager

cli = typer.Typer(add_completion=False, help="Run the Fugue MCP server over stdio.")


@cli.command()
def serve(
    url: Annotated[
        str,
        typer.Option(
            help="Loopback URL of the running fugue-web daemon.",
            envvar="FUGUE_WEB_URL",
        ),
    ] = "http://127.0.0.1:8420",
    direct: Annotated[
        bool,
        typer.Option(
            help="Run directly against local SQLite instead of forwarding to fugue-web.",
        ),
    ] = False,
    db: Annotated[
        Path | None,
        typer.Option(help="Optional SQLite DB path when using --direct."),
    ] = None,
    actor: Annotated[
        str,
        typer.Option(help="Actor name recorded in SQLite and core decision audit logs."),
    ] = DEFAULT_MCP_ACTOR,
) -> None:
    """Start the Fugue MCP server over stdin/stdout."""
    if direct:
        asyncio.run(_run_direct(db or default_db_path(), actor=actor))
        return

    if not is_loopback_origin(url):
        typer.echo(
            f"Refusing to connect fugue-mcp to non-loopback URL {url!r}. "
            "Use 127.0.0.1, localhost, or [::1].",
            err=True,
        )
        raise typer.Exit(code=2)

    token = os.environ.get("FUGUE_MCP_TOKEN", "").strip() or None
    control = HttpControlPlane(base_url=url, token=token)
    mcp = create_fugue_mcp_server(control, actor=actor)
    mcp.run(transport="stdio")


async def _run_direct(db_path: Path, *, actor: str) -> None:
    store = WebStore(db_path)
    await store.initialize()
    bus = EventBus(store)
    github = GlobalGithubService(store)
    sessions = SessionManager(store, bus, github)
    control = DirectControlPlane(store, bus, github, sessions)
    mcp = create_fugue_mcp_server(control, actor=actor)
    try:
        await mcp.run_stdio_async()
    finally:
        await sessions.shutdown()


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
