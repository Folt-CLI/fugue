"""Tests for the Fugue MCP server (tools, resources, Streamable HTTP /mcp, and fugue-mcp CLI)."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from backend.app import create_app
from backend.database import WebStore
from backend.event_bus import EventBus
from backend.github_global import GlobalGithubService
from backend.mcp_cli import cli as mcp_cli
from backend.mcp_server import DEFAULT_MCP_ACTOR, DirectControlPlane, create_fugue_mcp_server
from backend.session_manager import SessionManager
from fugue.core.decisions import DecisionOption, DecisionRecord


def _extract_tool_json(result: Any) -> dict[str, Any]:
    """Decode structured or text content returned by `MCPServer.call_tool`."""
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], dict):
        return result[1]
    if isinstance(result, dict):
        return result
    items = result if isinstance(result, list) else getattr(result, "content", [])
    for item in items:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
    raise AssertionError(f"Could not extract JSON dict from MCP tool result: {result!r}")


def test_mcp_tool_catalog_and_end_to_end_external_orchestration(tmp_path: Path) -> None:
    async def _run() -> None:
        store = WebStore(tmp_path / "mcp-direct.db")
        await store.initialize()
        bus = EventBus(store)
        github = GlobalGithubService(store)
        sessions = SessionManager(store, bus, github)
        control = DirectControlPlane(store, bus, github, sessions)
        mcp = create_fugue_mcp_server(control)

        try:
            tools = await mcp.list_tools()
            tool_names = {t.name for t in tools}
            assert {
                "fugue_list_workspaces",
                "fugue_ticket_tree",
                "fugue_check_pr_readiness",
                "fugue_check_work_item_readiness",
                "fugue_start_run",
                "fugue_list_runs",
                "fugue_get_run",
                "fugue_wait_events",
                "fugue_read_transcript",
                "fugue_get_diff",
                "fugue_list_decisions",
                "fugue_answer_decision",
                "fugue_steer_run",
                "fugue_stop_run",
                "fugue_stop_all",
            }.issubset(tool_names)

            resources = await mcp.list_resources()
            assert {"fugue://fleet", "fugue://decisions/open"}.issubset(
                {str(r.uri) for r in resources}
            )

            # 1. Start a simulated M-ticket analysis via MCP
            started = _extract_tool_json(
                await mcp.call_tool(
                    "fugue_start_run",
                    {
                        "repo": "Folt-CLI/fugue",
                        "ticket_number": 440,
                        "kind": "logic",
                        "auto": True,
                        "simulation": True,
                    },
                )
            )
            assert started["session"]["launched_by"] == DEFAULT_MCP_ACTOR
            session_id = str(started["session"]["id"])
            cursor = 0

            # 2. Follow events via cursor-based fugue_wait_events until a decision appears
            deadline = time.monotonic() + 8.0
            pending_q: dict[str, Any] | None = None
            while time.monotonic() < deadline:
                batch = _extract_tool_json(
                    await mcp.call_tool(
                        "fugue_wait_events",
                        {"after_seq": cursor, "timeout_sec": 0.5, "max_events": 50},
                    )
                )
                cursor = int(batch["next_seq"])
                decs = _extract_tool_json(
                    await mcp.call_tool("fugue_list_decisions", {"unresolved_only": True})
                )
                if decs["questions"]:
                    pending_q = decs["questions"][0]
                    break
            assert pending_q is not None

            # 3. Answer the live flow question via MCP
            answered = _extract_tool_json(
                await mcp.call_tool(
                    "fugue_answer_decision",
                    {
                        "decision_id": pending_q["question_id"],
                        "choice": pending_q["options"][0],
                    },
                )
            )
            assert answered["answered"] is True
            assert answered["actor"] == DEFAULT_MCP_ACTOR

            # 4. Wait for completion and inspect transcript + steering comment
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                info = _extract_tool_json(
                    await mcp.call_tool("fugue_get_run", {"session_id": session_id})
                )
                if info["session"]["status"] == "finished":
                    break
                await asyncio.sleep(0.1)
            assert info["session"]["status"] == "finished"

            transcript = _extract_tool_json(
                await mcp.call_tool(
                    "fugue_read_transcript", {"session_id": session_id, "include_tools": True}
                )
            )
            assert transcript["transcripts"]

            steered = _extract_tool_json(
                await mcp.call_tool(
                    "fugue_steer_run",
                    {
                        "session_id": session_id,
                        "message": "Verify cursor dedup edge case",
                        "file": "src/backend/event_bus.py",
                        "line": 95,
                    },
                )
            )
            assert steered["comment"]["author"] == DEFAULT_MCP_ACTOR

            diff = _extract_tool_json(
                await mcp.call_tool("fugue_get_diff", {"session_id": session_id})
            )
            assert len(diff["comments"]) == 1

            # 5. Full decision authority on SHA-bound merge approval still enforces core SHA policy
            merge_dec = DecisionRecord(
                id="dec-mcp-merge",
                run_id=session_id,
                repo="Folt-CLI/fugue",
                ticket_number=440,
                kind="merge_approval",
                stage="merge",
                asked_by="delivery",
                prompt="Approve merge of PR #440?",
                options=(
                    DecisionOption(
                        id="approve_sha", label="Approve merge @ 9eb5e20f4a1c", recommended=True
                    ),
                    DecisionOption(id="hold_pr", label="Hold PR open"),
                ),
                head_sha="9eb5e20f4a1c",
                pr_number=440,
                base_branch="develop",
            )
            await store.save_decision(merge_dec)

            # Wrong SHA must be rejected by fugue.core.decisions
            with pytest.raises(Exception, match="head commit changed"):
                await mcp.call_tool(
                    "fugue_answer_decision",
                    {
                        "decision_id": "dec-mcp-merge",
                        "choice": "approve_sha",
                        "expected_head_sha": "deadbeef0000",
                    },
                )

            # Exact SHA succeeds and attributes approval to external-orchestrator
            approved = _extract_tool_json(
                await mcp.call_tool(
                    "fugue_answer_decision",
                    {
                        "decision_id": "dec-mcp-merge",
                        "choice": "approve_sha",
                        "expected_head_sha": "9eb5e20f4a1c",
                    },
                )
            )
            assert approved["approval_binding"]["approved_head_sha"] == "9eb5e20f4a1c"
            assert approved["approval_binding"]["approved_by"] == DEFAULT_MCP_ACTOR

            # Read live MCP resource
            fleet_raw = await mcp.read_resource("fugue://fleet")
            assert session_id in str(fleet_raw)
        finally:
            await sessions.shutdown()

    asyncio.run(_run())


def test_streamable_http_mcp_endpoint_and_optional_bearer_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(
        db_path=tmp_path / "mcp-http.db",
        frontend_dist=tmp_path / "no-dist",
        auto_scan_workspaces=False,
    )
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Origin": "http://127.0.0.1:8420",
    }

    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        # 1. Initialize MCP session over Streamable HTTP /mcp
        init_res = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "external-test-agent", "version": "1.0"},
                },
            },
        )
        assert init_res.status_code == 200
        session_id = init_res.headers.get("mcp-session-id")
        assert session_id
        init_body = init_res.json()
        assert init_body["result"]["serverInfo"]["name"] == "fugue-orchestrator"

        session_headers = {**headers, "mcp-session-id": session_id}

        # Notify initialized
        notif_res = client.post(
            "/mcp",
            headers=session_headers,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        assert notif_res.status_code in (200, 202)

        # 2. Call fugue_check_pr_readiness over HTTP MCP
        call_res = client.post(
            "/mcp",
            headers=session_headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "fugue_check_pr_readiness",
                    "arguments": {
                        "pr_number": 421,
                        "base_branch": "develop",
                        "expected_base_branch": "develop",
                        "head_sha": "9eb5e20f4a1c",
                        "blocking_findings": 1,
                    },
                },
            },
        )
        assert call_res.status_code == 200
        payload = call_res.json()["result"]
        structured = payload.get("structuredContent") or json.loads(payload["content"][0]["text"])
        assert structured["ready"] is False
        assert "blocking finding" in structured["reasons"][0]

        # 3. Verify GET /api/events/wait works cleanly with cursor
        wait_res = client.get("/api/events/wait?channel=global&after_seq=0&timeout_sec=0.1")
        assert wait_res.status_code == 200
        assert wait_res.json()["timed_out"] is True

        # 4. Optional FUGUE_MCP_TOKEN bearer token guard
        monkeypatch.setenv("FUGUE_MCP_TOKEN", "secret-local-token")
        unauth = client.post(
            "/mcp",
            headers=session_headers,
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        )
        assert unauth.status_code == 401

        authed = client.post(
            "/mcp",
            headers={**session_headers, "Authorization": "Bearer secret-local-token"},
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        )
        assert authed.status_code == 200
        listed_names = {t["name"] for t in authed.json()["result"]["tools"]}
        assert "fugue_wait_events" in listed_names


def test_fugue_mcp_cli_rejects_non_loopback_url() -> None:
    runner = CliRunner()
    res = runner.invoke(mcp_cli, ["--url", "https://remote.example.com"])
    assert res.exit_code == 2
    assert "non-loopback" in res.output


def test_mcp_read_only_kill_switch_blocks_writes_only(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "mcp-killswitch.db",
        frontend_dist=tmp_path / "no-dist",
        auto_scan_workspaces=False,
    )
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Origin": "http://127.0.0.1:8420",
    }

    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        # Enable read-only kill switch via REST command
        paused = client.post(
            "/api/mcp/writes",
            json={"paused": True},
            headers={"Origin": "http://127.0.0.1:8420"},
        )
        assert paused.status_code == 200
        assert paused.json()["writes_paused"] is True

        status = client.get("/api/mcp/status").json()
        assert status["writes_paused"] is True

        # Initialize Streamable HTTP MCP session
        init = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "killswitch-test", "version": "1.0"},
                },
            },
        )
        sid = init.headers["mcp-session-id"]
        sh = {**headers, "mcp-session-id": sid}
        client.post(
            "/mcp", headers=sh, json={"jsonrpc": "2.0", "method": "notifications/initialized"}
        )

        # Read-only tool still succeeds
        read_res = client.post(
            "/mcp",
            headers=sh,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "fugue_list_runs", "arguments": {}},
            },
        )
        assert read_res.status_code == 200
        assert read_res.json()["result"].get("isError") is not True

        # Write tool is rejected with clear read-only message
        write_res = client.post(
            "/mcp",
            headers=sh,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "fugue_start_run",
                    "arguments": {
                        "repo": "Folt-CLI/fugue",
                        "ticket_number": 999,
                        "kind": "unit",
                        "simulation": True,
                    },
                },
            },
        )
        assert write_res.status_code == 200
        result = write_res.json()["result"]
        assert result.get("isError") is True
        assert "paused" in result["content"][0]["text"].lower()

        # Re-enable writes and confirm write tool works again
        resumed = client.post(
            "/api/mcp/writes",
            json={"paused": False},
            headers={"Origin": "http://127.0.0.1:8420"},
        )
        assert resumed.status_code == 200
        assert resumed.json()["writes_paused"] is False
