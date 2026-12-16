"""Tests for the global FastAPI + SQLite Fugue Web Command Center backend."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from backend.app import create_app
from backend.security import is_loopback_host, is_loopback_origin
from backend.server import cli as server_cli


def _make_client(tmp_path: Path) -> TestClient:
    app = create_app(
        db_path=tmp_path / "web-test.db",
        frontend_dist=tmp_path / "no-dist",
        auto_scan_workspaces=False,
    )
    return TestClient(app)


def test_health_and_preferences_roundtrip(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        res = client.get("/api/health")
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "online"
        assert body["active_sessions"] == 0

        prefs = client.get("/api/preferences").json()
        assert prefs["hud_theme"] == "bojan-obsidian"
        assert prefs["operator_name"] == "Bojan"

        prefs["operator_name"] = "Bojan Ivanovski"
        prefs["hud_theme"] = "arc-amber"
        prefs["default_batch_size"] = 6
        updated = client.put("/api/preferences", json=prefs)
        assert updated.status_code == 200
        assert updated.json()["operator_name"] == "Bojan Ivanovski"
        assert updated.json()["hud_theme"] == "arc-amber"

        reloaded = client.get("/api/preferences").json()
        assert reloaded["operator_name"] == "Bojan Ivanovski"
        assert reloaded["default_batch_size"] == 6


def test_multi_m_analysis_interactive_decision_and_orchestrator(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        # Launch 2 concurrent M-ticket analyses in simulation mode
        batch = client.post(
            "/api/sessions/batch-analysis",
            json={
                "repo": "Folt-CLI/fugue",
                "ticket_numbers": [402, 415],
                "auto": True,
                "simulation": True,
            },
        )
        assert batch.status_code == 200
        sessions = batch.json()["sessions"]
        assert len(sessions) == 2

        # Wait briefly for both simulated M analyses to reach the Select Solution decision
        deadline = time.monotonic() + 8.0
        pending = []
        while time.monotonic() < deadline:
            pending = client.get("/api/questions").json()["questions"]
            if len(pending) >= 2:
                break
            time.sleep(0.1)
        assert len(pending) == 2

        # Orchestrator tactical briefing sees both active sessions and pending decisions
        send_res = client.post(
            "/api/orchestrator/messages", json={"text": "/status", "mode": "local"}
        )
        assert send_res.status_code == 200
        deadline = time.monotonic() + 4.0
        msgs = []
        while time.monotonic() < deadline:
            msgs = client.get("/api/orchestrator/messages").json()["messages"]
            if any(m["role"] == "assistant" for m in msgs):
                break
            time.sleep(0.05)
        assistant_msgs = [m for m in msgs if m["role"] == "assistant"]
        assert assistant_msgs
        assert "FUGUE Tactical Briefing" in assistant_msgs[-1]["content"]

        # Answer both pending decisions and verify both sessions finish cleanly
        for q in pending:
            ans = client.post(
                f"/api/sessions/{q['session_id']}/questions/{q['question_id']}/answer",
                json={"values": [q["options"][0]]},
            )
            assert ans.status_code == 200
            assert ans.json()["answered"] is True

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            all_s = client.get("/api/sessions?kind=logic").json()["sessions"]
            if all(s["status"] == "finished" for s in all_s):
                break
            time.sleep(0.1)

        final_sessions = client.get("/api/sessions?kind=logic").json()["sessions"]
        assert len(final_sessions) == 2
        assert all(s["status"] == "finished" for s in final_sessions)

        # Verify events were persisted in SQLite
        detail = client.get(f"/api/sessions/{final_sessions[0]['id']}").json()
        kinds = [e["kind"] for e in detail["events"]]
        assert "run_started" in kinds
        assert "run_finished" in kinds


def test_unit_session_thread_message_and_tools_list(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        tools_res = client.get("/api/orchestrator/tools")
        assert tools_res.status_code == 200
        names = {t["name"] for t in tools_res.json()["tools"]}
        assert "list_active_sessions" in names
        assert "github_list_projects" in names
        assert "github_list_repos" in names
        assert "launch_session" in names

        launch = client.post(
            "/api/sessions",
            json={
                "kind": "unit",
                "repo": "Folt-CLI/fugue",
                "ticket_number": 417,
                "auto": True,
                "simulation": True,
            },
        )
        assert launch.status_code == 200
        sid = launch.json()["session"]["id"]

        msg = client.post(
            f"/api/sessions/{sid}/threads/message",
            json={"thread": "implementer", "text": "Focus on edge cases"},
        )
        assert msg.status_code == 200
        assert msg.json()["delivered"] is True

        settings_res = client.get("/api/settings")
        assert settings_res.status_code == 200
        assert any(s["key"] == "work.batch_size" for s in settings_res.json()["settings"])

        brief_res = client.get("/api/briefing")
        assert brief_res.status_code == 200
        brief = brief_res.json()
        assert "Bojan" in brief["greeting"]
        assert brief["spoken_script"]
        assert len(brief["activity_series"]) == 7
        assert "kpis" in brief


def test_localhost_binding_and_origin_protection(tmp_path: Path) -> None:
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("localhost")
    assert is_loopback_host("::1")
    assert not is_loopback_host("0.0.0.0")
    assert not is_loopback_host("192.168.1.5")

    assert is_loopback_origin("http://127.0.0.1:8420")
    assert is_loopback_origin("http://localhost:5173")
    assert not is_loopback_origin("https://evil.example.com")

    runner = CliRunner()
    bad_host = runner.invoke(server_cli, ["--host", "0.0.0.0"])
    assert bad_host.exit_code == 2
    assert "non-loopback" in bad_host.output

    with _make_client(tmp_path) as client:
        # Cross-origin POST is blocked
        blocked = client.post(
            "/api/orchestrator/messages",
            json={"text": "/status", "mode": "local"},
            headers={"Origin": "https://evil.example.com"},
        )
        assert blocked.status_code == 403

        # Cross-site Sec-Fetch-Site is blocked
        blocked_fetch = client.post(
            "/api/orchestrator/messages",
            json={"text": "/status", "mode": "local"},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert blocked_fetch.status_code == 403

        # Localhost origin is permitted
        allowed = client.post(
            "/api/orchestrator/messages",
            json={"text": "/status", "mode": "local"},
            headers={"Origin": "http://127.0.0.1:5173", "Sec-Fetch-Site": "same-site"},
        )
        assert allowed.status_code == 200

        # POST /api/github/token endpoint is removed
        removed = client.post("/api/github/token", json={"token": "ghp_invalid"})
        assert removed.status_code in (404, 405)
