"""CLI entry point for launching the Fugue Web Command Center (localhost-only)."""

from __future__ import annotations

import os
from typing import Annotated

import typer
import uvicorn

from backend.security import is_loopback_host

cli = typer.Typer(help="Launch the local-only Fugue Web Orchestrator.")


@cli.command()
def serve(
    host: Annotated[
        str,
        typer.Option("--host", help="Local loopback bind address (127.0.0.1, localhost, or ::1)."),
    ] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", "-p", help="Port to listen on.")] = 8420,
    db: Annotated[str | None, typer.Option("--db", help="Path to SQLite database file.")] = None,
    reload: Annotated[bool, typer.Option("--reload", help="Auto-reload on code edits.")] = False,
) -> None:
    """Start the FastAPI + SQLite Fugue Web Orchestrator bound strictly to localhost."""
    if not is_loopback_host(host):
        typer.echo(
            f"Refusing to bind to non-loopback host {host!r}. Use 127.0.0.1, localhost, or ::1.",
            err=True,
        )
        raise typer.Exit(code=2)
    if db:
        os.environ["FUGUE_WEB_DB"] = db
    uvicorn.run("backend.app:app", host=host, port=port, reload=reload)


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
