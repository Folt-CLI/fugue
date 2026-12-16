"""Localhost-only binding and cross-origin protection for state-changing requests."""

from __future__ import annotations

import hmac
import os
from collections.abc import Awaitable, Callable
from urllib.parse import urlparse

from fastapi import Request, Response
from fastapi.responses import JSONResponse

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
LOCALHOST_ORIGIN_REGEX = r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$"


def is_loopback_host(host: str) -> bool:
    """Return whether `host` resolves strictly to a local loopback interface."""
    normalized = host.strip().lower().strip("[]")
    return normalized in LOOPBACK_HOSTS


def is_loopback_origin(url: str) -> bool:
    """Return whether an HTTP Origin or Referer URL points to localhost only."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if not parsed.hostname:
        return False
    return is_loopback_host(parsed.hostname)


async def enforce_localhost_origin(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Reject cross-site state-changing requests and enforce optional MCP bearer token."""
    expected_mcp_token = os.environ.get("FUGUE_MCP_TOKEN", "").strip()
    if expected_mcp_token and (request.url.path == "/mcp" or request.url.path.startswith("/mcp/")):
        auth = request.headers.get("authorization", "").strip()
        prefix = "Bearer "
        provided = auth[len(prefix) :].strip() if auth.startswith(prefix) else ""
        if not provided or not hmac.compare_digest(provided, expected_mcp_token):
            return JSONResponse(
                status_code=401,
                content={"detail": "Missing or invalid FUGUE_MCP_TOKEN bearer token."},
            )

    if request.method.upper() in STATE_CHANGING_METHODS:
        fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
        if fetch_site == "cross-site":
            return JSONResponse(
                status_code=403,
                content={"detail": "Cross-site state-changing requests are forbidden."},
            )

        origin = request.headers.get("origin", "").strip()
        if origin and not is_loopback_origin(origin):
            return JSONResponse(
                status_code=403,
                content={"detail": f"Origin {origin!r} is not an allowed localhost origin."},
            )

        if not origin:
            referer = request.headers.get("referer", "").strip()
            if referer and not is_loopback_origin(referer):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Cross-origin Referer is not allowed."},
                )

    return await call_next(request)
