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


def test_sse_persisted_event_log_and_last_event_id_resume(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        # Legacy WebSocket endpoints are removed
        assert client.get("/ws/global").status_code == 404

        # Publish two global events via POST commands
        d1 = client.post(
            "/api/decisions",
            json={
                "id": "dec-q-1",
                "run_id": "run-118",
                "repo": "Bojan-Ivanovski/tixyo",
                "ticket_number": 118,
                "kind": "question",
                "stage": "analyse",
                "asked_by": "analyst",
                "prompt": "Global SQLite event log?",
                "options": [
                    {"id": "global_db", "label": "Single WAL store", "recommended": True},
                    {"id": "per_repo", "label": "Per-repo stores"},
                ],
            },
        )
        assert d1.status_code == 200
        seq1 = d1.json()["seq"]

        d2 = client.post(
            "/api/decisions/dec-q-1/resolve",
            json={"choice": "global_db"},
        )
        assert d2.status_code == 200
        seq2 = d2.json()["seq"]
        assert seq2 > seq1

        # Persisted log endpoint returns monotonically increasing sequence numbers
        log_res = client.get("/api/events/log?channel=global&after_seq=0")
        assert log_res.status_code == 200
        events = log_res.json()["events"]
        assert [e["seq"] for e in events] == [seq1, seq2]
        assert [e["event_type"] for e in events] == ["decision_created", "decision_resolved"]

        # SSE resume with Last-Event-ID skips seq1 and replays only seq2
        with client.stream(
            "GET",
            "/api/events/global?max_events=1",
            headers={"Last-Event-ID": str(seq1)},
        ) as stream:
            assert stream.status_code == 200
            assert "text/event-stream" in stream.headers["content-type"]
            body = "".join(stream.iter_text())

        assert f"id: {seq2}\n" in body
        assert "event: decision_resolved\n" in body
        assert f"id: {seq1}\n" not in body


def test_decision_endpoints_delegate_readiness_selection_and_sha_binding_to_core(
    tmp_path: Path,
) -> None:
    with _make_client(tmp_path) as client:
        # Readiness checks forward directly to fugue.core.decisions
        pr_bad = client.post(
            "/api/decisions/readiness/pr",
            json={
                "pr_number": 424,
                "state": "open",
                "draft": False,
                "base_branch": "develop",
                "expected_base_branch": "develop",
                "head_sha": "292bcee8d10a",
                "mergeable": True,
                "failed_checks": [],
                "blocking_findings": 1,
            },
        )
        assert pr_bad.status_code == 200
        assert pr_bad.json()["ready"] is False
        assert "blocking finding" in pr_bad.json()["reasons"][0]

        wi_bad = client.post(
            "/api/decisions/readiness/work-item",
            json={"ticket_number": 425, "size": "M", "has_solution_selection": False},
        )
        assert wi_bad.status_code == 200
        assert wi_bad.json()["ready"] is False

        # Create a merge approval decision bound to exact head SHA
        create_res = client.post(
            "/api/decisions",
            json={
                "id": "dec-merge-402",
                "run_id": "run-402",
                "repo": "Folt-CLI/fugue",
                "ticket_number": 402,
                "kind": "merge_approval",
                "stage": "merge",
                "asked_by": "delivery",
                "prompt": "Approve merge of PR #421 into develop?",
                "options": [
                    {
                        "id": "approve_sha",
                        "label": "Approve merge @ 9eb5e20f4a1c",
                        "recommended": True,
                    },
                    {"id": "hold_pr", "label": "Hold PR open"},
                ],
                "head_sha": "9eb5e20f4a1c",
                "pr_number": 421,
                "base_branch": "develop",
            },
        )
        assert create_res.status_code == 200

        # Stale head SHA is rejected with 409 Conflict by fugue.core.decisions
        stale = client.post(
            "/api/decisions/dec-merge-402/resolve",
            json={"choice": "approve_sha", "expected_head_sha": "deadbeef0000"},
        )
        assert stale.status_code == 409
        assert "head commit changed" in stale.json()["detail"]

        # Unknown option is rejected with 400 Bad Request
        invalid_choice = client.post(
            "/api/decisions/dec-merge-402/resolve",
            json={"choice": "nonexistent"},
        )
        assert invalid_choice.status_code == 400

        # Exact head SHA succeeds and records an ApprovalBinding
        approved = client.post(
            "/api/decisions/dec-merge-402/resolve",
            json={"choice": "approve_sha", "expected_head_sha": "9eb5e20f4a1c"},
        )
        assert approved.status_code == 200
        assert approved.json()["approval_binding"]["approved_head_sha"] == "9eb5e20f4a1c"

        # Verifying against same SHA succeeds; verifying against moved SHA invalidates
        still_valid = client.post(
            "/api/decisions/dec-merge-402/verify-merge",
            json={"current_head_sha": "9eb5e20f4a1c", "current_base_branch": "develop"},
        )
        assert still_valid.status_code == 200
        assert still_valid.json()["valid"] is True

        invalidated = client.post(
            "/api/decisions/dec-merge-402/verify-merge",
            json={"current_head_sha": "abcdef123456", "current_base_branch": "develop"},
        )
        assert invalidated.status_code == 200
        assert invalidated.json()["valid"] is False
        assert "approval invalidated" in invalidated.json()["reasons"][0]

        # Stop-all emits a sequence-numbered SSE event
        stopped = client.post("/api/decisions/stop-all")
        assert stopped.status_code == 200
        assert stopped.json()["seq"] > approved.json()["seq"]


def test_event_bus_sse_deduplicates_without_gap(tmp_path: Path) -> None:
    import asyncio

    from backend.database import WebStore
    from backend.event_bus import EventBus

    async def _run() -> list[str]:
        store = WebStore(tmp_path / "sse-race.db")
        await store.initialize()
        bus = EventBus(store)
        e1 = await bus.publish("global", {"type": "decision_created", "id": "a"})
        e2 = await bus.publish("global", {"type": "decision_created", "id": "b"})

        frames: list[str] = []

        async def _consumer() -> None:
            async for frame in bus.stream_sse(
                "global", last_event_id=e1.seq, heartbeat_seconds=0.5, max_events=2
            ):
                frames.append(frame)

        task = asyncio.create_task(_consumer())
        await asyncio.sleep(0.05)
        e3 = await bus.publish("global", {"type": "decision_resolved", "id": "b"})
        await asyncio.wait_for(task, timeout=3.0)
        assert f"id: {e2.seq}\n" in frames[0]
        assert f"id: {e3.seq}\n" in frames[1]
        return frames

    frames = asyncio.run(_run())
    assert len(frames) == 2


def test_telemetry_summary_and_session_review_comments(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        launch = client.post(
            "/api/sessions",
            json={
                "kind": "unit",
                "repo": "Folt-CLI/fugue",
                "ticket_number": 430,
                "auto": True,
                "simulation": True,
            },
        )
        assert launch.status_code == 200
        sid = launch.json()["session"]["id"]

        # Wait briefly for step events to accumulate
        deadline = time.monotonic() + 6.0
        summary: dict[str, object] = {}
        while time.monotonic() < deadline:
            summary = client.get("/api/telemetry/summary").json()
            lanes = summary.get("timeline_lanes", [])
            if isinstance(lanes, list) and lanes and lanes[0].get("spans"):
                break
            time.sleep(0.1)

        assert summary["timeline_lanes"]
        assert summary["usage_rows"]
        assert "totals" in summary

        # Post a real inline review comment and verify it appears in /diff
        comment_res = client.post(
            f"/api/sessions/{sid}/review-comments",
            json={"file": "src/backend/app.py", "line": 42, "body": "Check error status code"},
        )
        assert comment_res.status_code == 200
        assert comment_res.json()["comment"]["line"] == 42

        diff_res = client.get(f"/api/sessions/{sid}/diff")
        assert diff_res.status_code == 200
        comments = diff_res.json()["comments"]
        assert len(comments) == 1
        assert comments[0]["body"] == "Check error status code"


def test_github_ticket_tree_hierarchy_and_dependency_modes() -> None:
    from backend.github_global import build_ticket_tree
    from backend.models import GithubIssueRef, GithubTicketRelationNode

    epic = GithubTicketRelationNode(
        id="Folt-CLI/fugue#1",
        repo="Folt-CLI/fugue",
        number=1,
        title="Release v0.5",
        state="open",
        issue_type="Epic",
        sub_issues=[GithubIssueRef(repo="Folt-CLI/fugue", number=10, title="Core policy")],
    )
    feature = GithubTicketRelationNode(
        id="Folt-CLI/fugue#10",
        repo="Folt-CLI/fugue",
        number=10,
        title="Core policy",
        state="open",
        issue_type="Feature",
        parent=GithubIssueRef(repo="Folt-CLI/fugue", number=1, title="Release v0.5"),
        sub_issues=[
            GithubIssueRef(repo="Folt-CLI/fugue", number=11, title="Unit A", state="closed"),
            GithubIssueRef(repo="Folt-CLI/fugue", number=12, title="Unit B", state="open"),
        ],
    )
    unit_a = GithubTicketRelationNode(
        id="Folt-CLI/fugue#11",
        repo="Folt-CLI/fugue",
        number=11,
        title="Unit A",
        state="open",
        issue_type="Task",
        parent=GithubIssueRef(repo="Folt-CLI/fugue", number=10, title="Core policy"),
        blocking=[GithubIssueRef(repo="Folt-CLI/fugue", number=12, title="Unit B", state="open")],
    )
    unit_b = GithubTicketRelationNode(
        id="Folt-CLI/fugue#12",
        repo="Folt-CLI/fugue",
        number=12,
        title="Unit B",
        state="open",
        issue_type="Task",
        parent=GithubIssueRef(repo="Folt-CLI/fugue", number=10, title="Core policy"),
        blocked_by=[GithubIssueRef(repo="Folt-CLI/fugue", number=11, title="Unit A", state="open")],
    )

    hierarchy = build_ticket_tree([unit_b, feature, epic, unit_a], mode="hierarchy")
    assert len(hierarchy["roots"]) == 1
    root = hierarchy["roots"][0]
    assert root["id"] == "Folt-CLI/fugue#1"
    assert root["children"][0]["id"] == "Folt-CLI/fugue#10"
    child_ids = [c["id"] for c in root["children"][0]["children"]]
    assert child_ids == ["Folt-CLI/fugue#11", "Folt-CLI/fugue#12"]
    assert root["children"][0]["children"][1]["open_blocker_count"] == 1
    assert hierarchy["stats"]["blocked"] == 1
    edge_kinds = {e["kind"] for e in hierarchy["edges"]}
    assert edge_kinds == {"parent", "blocks"}

    deps = build_ticket_tree([unit_b, feature, epic, unit_a], mode="dependencies")
    unit_a_branch = next(r for r in deps["roots"] if r["id"] == "Folt-CLI/fugue#11")
    assert [c["id"] for c in unit_a_branch["children"]] == ["Folt-CLI/fugue#12"]


def test_usage_reported_telemetry_pr_diff_fallback_and_worktree_prune(tmp_path: Path) -> None:
    import asyncio
    import subprocess

    from backend.github_global import GlobalGithubService
    from backend.models import SessionEventRecord, SessionKind, SessionStatus, SessionSummary
    from backend.telemetry import build_telemetry_summary, read_session_diff

    session = SessionSummary(
        id="sess-usage-1",
        kind=SessionKind.UNIT,
        repo="Folt-CLI/fugue",
        ticket_number=501,
        flow_name="unit",
        status=SessionStatus.FINISHED,
        step="review",
        pull_request=501,
        created_at="2026-12-16T00:00:00+00:00",
        updated_at="2026-12-16T00:02:00+00:00",
    )
    events = [
        SessionEventRecord(
            seq=1,
            session_id=session.id,
            kind="step_started",
            payload={"step": "implement"},
            created_at="2026-12-16T00:00:05+00:00",
        ),
        SessionEventRecord(
            seq=2,
            session_id=session.id,
            kind="usage_reported",
            payload={"agent": "implementer", "tokens_in": 12400, "tokens_out": 3100},
            created_at="2026-12-16T00:01:00+00:00",
        ),
        SessionEventRecord(
            seq=3,
            session_id=session.id,
            kind="step_finished",
            payload={"step": "implement", "detail": "done"},
            created_at="2026-12-16T00:01:05+00:00",
        ),
        SessionEventRecord(
            seq=4,
            session_id=session.id,
            kind="output",
            payload={
                "agent": "reviewer",
                "text": "Blocking: src/backend/app.py:88 - Missing origin header check",
            },
            created_at="2026-12-16T00:01:30+00:00",
        ),
    ]

    summary = build_telemetry_summary([session], {session.id: events})
    assert summary["totals"]["tokens_in"] == 12400
    assert summary["totals"]["tokens_out"] == 3100
    assert summary["usage_rows"][0]["tokens_in"] == 12400

    class _FakeGithub:
        async def get_pull_diff_and_comments(
            self, repo: str, pr_number: int
        ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
            return (
                [
                    {
                        "filename": "src/backend/app.py",
                        "patch": "@@ -87,2 +87,3 @@\n line1\n+added_check()\n line2",
                    }
                ],
                [
                    {
                        "id": "gh-1",
                        "file": "src/backend/app.py",
                        "line": 88,
                        "author": "reviewer",
                        "body": "Looks good after fix",
                        "routed_to_implementer": False,
                    }
                ],
            )

    diff = asyncio.run(read_session_diff(session, events, github=_FakeGithub()))
    assert diff["files"][0]["file"] == "src/backend/app.py"
    assert len(diff["comments"]) == 1
    assert len(diff["findings"]) == 1
    assert diff["findings"][0]["severity"] == "blocking"
    assert diff["findings"][0]["line"] == 88

    # Safe worktree pruning on a real temporary Git repository
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    subprocess.run(["git", "-C", str(repo_dir), "init", "-b", "develop"], check=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "t@example.com"], check=True
    )
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test"], check=True)
    (repo_dir / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True)

    clean_wt = tmp_path / "wt-clean"
    dirty_wt = tmp_path / "wt-dirty"
    subprocess.run(
        ["git", "-C", str(repo_dir), "worktree", "add", "-b", "merged-br", str(clean_wt)],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "worktree", "add", "-b", "dirty-br", str(dirty_wt)],
        check=True,
    )
    (dirty_wt / "untracked.txt").write_text("wip\n", encoding="utf-8")

    pruned = GlobalGithubService._prune_worktrees_sync(repo_dir, "develop", True)
    assert str(clean_wt) in pruned["removed"]
    assert any(s["path"] == str(dirty_wt) and "dirty" in s["reason"] for s in pruned["skipped"])
