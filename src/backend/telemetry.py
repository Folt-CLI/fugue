"""Real telemetry aggregation and local worktree diff inspection for the web orchestrator.

All timeline spans, per-stage durations, token counts, and diffs are derived strictly from
persisted SQLite session events and local Git worktrees — never fabricated.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend.models import SessionEventRecord, SessionSummary

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_FINDING_RE = re.compile(
    r"(?i)\b(?P<sev>blocking|non-blocking)\b[^:\n]*:\s*"
    r"(?:`?(?P<file>[\w./-]+\.[A-Za-z0-9]+):(?P<line>\d+)`?\s*[-—:]\s*)?"
    r"(?P<msg>.+)"
)


def _parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed
    except ValueError:
        return None


def _seconds_between(start: datetime | None, end: datetime | None) -> int:
    if start is None or end is None:
        return 0
    return max(0, int((end - start).total_seconds()))


def build_telemetry_summary(
    sessions: list[SessionSummary],
    events_by_session: dict[str, list[SessionEventRecord]],
) -> dict[str, Any]:
    """Build real execution timeline lanes and per-stage usage rows from SQLite records."""
    now = datetime.now(UTC)
    timeline_lanes: list[dict[str, Any]] = []
    usage_rows: list[dict[str, Any]] = []

    for session in sessions:
        events = events_by_session.get(session.id, [])
        session_start = _parse_iso(session.created_at)
        session_end = _parse_iso(session.updated_at) or now

        step_started_at: dict[str, datetime] = {}
        step_ended_at: dict[str, datetime] = {}
        step_status: dict[str, str] = {}
        step_detail: dict[str, str] = {}
        step_role: dict[str, str] = {}
        step_tokens_in: dict[str, int | None] = {}
        step_tokens_out: dict[str, int | None] = {}
        step_order: list[str] = []
        active_agent_role = "engine"
        current_step_name = ""

        for ev in events:
            ev_ts = _parse_iso(ev.created_at)
            kind = ev.kind
            payload = ev.payload
            if kind == "agent_started" and payload.get("agent"):
                active_agent_role = str(payload["agent"])
            elif kind == "agent_finished":
                active_agent_role = "engine"
            elif kind == "step_started":
                name = str(payload.get("step") or "")
                if name:
                    current_step_name = name
                    if name not in step_started_at:
                        step_order.append(name)
                        if ev_ts is not None:
                            step_started_at[name] = ev_ts
                    step_status[name] = "running"
                    step_role.setdefault(name, active_agent_role)
            elif kind == "step_finished":
                name = str(payload.get("step") or "")
                if name:
                    current_step_name = name
                    if name not in step_order:
                        step_order.append(name)
                    if ev_ts is not None:
                        step_ended_at[name] = ev_ts
                    step_status[name] = "done"
                    if payload.get("detail"):
                        step_detail[name] = str(payload["detail"])
            elif kind == "step_failed":
                name = str(payload.get("step") or "")
                if name:
                    current_step_name = name
                    if name not in step_order:
                        step_order.append(name)
                    if ev_ts is not None:
                        step_ended_at[name] = ev_ts
                    step_status[name] = "failed"
                    if payload.get("message"):
                        step_detail[name] = str(payload["message"])

            # Capture real token usage emitted by core `UsageReported` or adapter events
            tin = payload.get("tokens_in") or payload.get("input_tokens")
            tout = payload.get("tokens_out") or payload.get("output_tokens")
            step_name = str(payload.get("step") or current_step_name or session.step or "")
            if not step_name and kind == "usage_reported":
                step_name = str(payload.get("agent") or "agent")
                if step_name not in step_order:
                    step_order.append(step_name)
                    step_status.setdefault(step_name, "done")
                    step_role.setdefault(step_name, str(payload.get("agent") or "agent"))
            if step_name and isinstance(tin, int) and tin > 0:
                step_tokens_in[step_name] = (step_tokens_in.get(step_name) or 0) + tin
            if step_name and isinstance(tout, int) and tout > 0:
                step_tokens_out[step_name] = (step_tokens_out.get(step_name) or 0) + tout

        # Include declared steps from SessionSummary if no step events were recorded yet
        for st in session.steps:
            if st.name not in step_order:
                step_order.append(st.name)
            step_status.setdefault(st.name, st.status)
            if st.detail and st.name not in step_detail:
                step_detail[st.name] = st.detail

        # Compute lane spans relative to this session's start
        spans: list[dict[str, Any]] = []
        base_ts = session_start or (min(step_started_at.values()) if step_started_at else now)
        total_span_sec = max(1, _seconds_between(base_ts, session_end))

        for name in step_order:
            status = step_status.get(name, "pending")
            if status == "pending":
                continue
            st_start = step_started_at.get(name, base_ts)
            if status == "running" and session.status.value in ("running", "waiting", "held"):
                st_end = now
            else:
                st_end = step_ended_at.get(name, session_end)
            dur = _seconds_between(st_start, st_end)
            offset = _seconds_between(base_ts, st_start)
            effective_status = (
                "waiting" if (status == "running" and session.status.value == "waiting") else status
            )
            spans.append(
                {
                    "id": f"{session.id}-{name}",
                    "stage": name,
                    "label": name,
                    "status": effective_status,
                    "start_sec": offset,
                    "duration_sec": max(1, dur),
                    "note": step_detail.get(name, ""),
                }
            )
            usage_rows.append(
                {
                    "key": f"{session.id}-{name}",
                    "session_id": session.id,
                    "repo": session.repo,
                    "ticket_number": session.ticket_number,
                    "stage": name,
                    "role": step_role.get(name, "engine"),
                    "status": effective_status,
                    "duration_sec": dur,
                    "tokens_in": step_tokens_in.get(name),
                    "tokens_out": step_tokens_out.get(name),
                }
            )

        timeline_lanes.append(
            {
                "session_id": session.id,
                "repo": session.repo,
                "ticket_number": session.ticket_number,
                "ticket_title": session.ticket_title,
                "kind": session.kind.value,
                "status": session.status.value,
                "total_sec": max(
                    total_span_sec,
                    max((s["start_sec"] + s["duration_sec"] for s in spans), default=1),
                ),
                "spans": spans,
            }
        )

    total_elapsed_sec = sum(int(r["duration_sec"]) for r in usage_rows)
    total_tokens_in = sum(int(r["tokens_in"]) for r in usage_rows if r["tokens_in"] is not None)
    total_tokens_out = sum(int(r["tokens_out"]) for r in usage_rows if r["tokens_out"] is not None)

    return {
        "timeline_lanes": timeline_lanes,
        "usage_rows": usage_rows,
        "totals": {
            "elapsed_sec": total_elapsed_sec,
            "tokens_in": total_tokens_in,
            "tokens_out": total_tokens_out,
        },
    }


def _parse_unified_diff(raw_diff: str) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    current_file: dict[str, Any] | None = None
    old_ln = 0
    new_ln = 0

    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            parts = line.split(" b/", 1)
            filename = parts[1].strip() if len(parts) == 2 else line
            current_file = {"file": filename, "lines": []}
            files.append(current_file)
            continue
        if current_file is None:
            continue
        if line.startswith(("--- ", "+++ ", "index ", "new file", "deleted file")):
            continue
        hunk = _HUNK_RE.match(line)
        if hunk:
            old_ln = int(hunk.group(1))
            new_ln = int(hunk.group(2))
            continue
        if line.startswith("+"):
            current_file["lines"].append(
                {"old_line": None, "new_line": new_ln, "kind": "add", "text": line[1:]}
            )
            new_ln += 1
        elif line.startswith("-"):
            current_file["lines"].append(
                {"old_line": old_ln, "new_line": None, "kind": "del", "text": line[1:]}
            )
            old_ln += 1
        elif line.startswith(" "):
            current_file["lines"].append(
                {"old_line": old_ln, "new_line": new_ln, "kind": "context", "text": line[1:]}
            )
            old_ln += 1
            new_ln += 1
    return files


def _read_git_diff_sync(directory: Path) -> tuple[str, str]:
    if not directory.is_dir():
        return "", "No local worktree available for this session."
    for args in (
        ["git", "-C", str(directory), "diff", "HEAD"],
        ["git", "-C", str(directory), "diff", "develop...HEAD"],
        ["git", "-C", str(directory), "diff", "HEAD~1...HEAD"],
    ):
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=8.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout, " ".join(args[3:])
    return "", "Working tree clean — no uncommitted or branch diff found."


def _extract_structured_findings(events: list[SessionEventRecord]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = [ev.payload for ev in events if ev.kind == "review_finding"]
    seen = {
        (str(f.get("file", "")), int(f.get("line", 0) or 0), str(f.get("explanation", "")))
        for f in findings
    }
    for ev in events:
        if ev.kind not in ("output", "conversation_reply", "conversation_output"):
            continue
        actor = str(ev.payload.get("agent") or ev.payload.get("thread") or "").casefold()
        if "review" not in actor:
            continue
        text = str(ev.payload.get("text") or "")
        for idx, raw_line in enumerate(text.splitlines()):
            match = _FINDING_RE.search(raw_line.strip())
            if not match:
                continue
            sev = "blocking" if match.group("sev").casefold() == "blocking" else "non-blocking"
            filename = match.group("file") or "pull-request"
            line_no = int(match.group("line") or 1)
            msg = match.group("msg").strip()
            key = (filename, line_no, msg)
            if key in seen:
                continue
            seen.add(key)
            findings.append(
                {
                    "id": f"rf-{ev.seq}-{idx}",
                    "severity": sev,
                    "file": filename,
                    "line": line_no,
                    "scenario": "",
                    "trigger": "",
                    "explanation": msg,
                    "suggested_fix": "",
                    "status": "open",
                }
            )
    return findings


def _parse_pr_files(raw_files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    parsed: list[dict[str, Any]] = []
    for entry in raw_files:
        filename = str(entry.get("filename") or "")
        patch = str(entry.get("patch") or "")
        if not filename or not patch:
            continue
        synthetic = f"diff --git a/{filename} b/{filename}\n{patch}"
        parsed.extend(_parse_unified_diff(synthetic))
    return parsed


async def read_session_diff(
    session: SessionSummary,
    events: list[SessionEventRecord],
    *,
    github: Any | None = None,
) -> dict[str, Any]:
    """Inspect real git diff for a session's worktree or GitHub PR fallback plus findings."""
    raw_path = (session.worktree_path or session.workspace_path or "").strip()
    raw_diff = ""
    diff_source = "No local worktree or workspace path recorded."
    if raw_path:
        raw_diff, diff_source = await asyncio.to_thread(_read_git_diff_sync, Path(raw_path))

    files = _parse_unified_diff(raw_diff)
    comments: list[dict[str, Any]] = [ev.payload for ev in events if ev.kind == "review_comment"]

    if not files and session.pull_request is not None and github is not None:
        try:
            pr_files, pr_comments = await github.get_pull_diff_and_comments(
                session.repo, session.pull_request
            )
            if pr_files:
                files = _parse_pr_files(pr_files)
                diff_source = f"GitHub PR #{session.pull_request} ({len(files)} files)"
            if pr_comments:
                comments.extend(pr_comments)
        except Exception:
            pass

    findings = _extract_structured_findings(events)
    return {
        "session_id": session.id,
        "source": diff_source,
        "files": files,
        "comments": comments,
        "findings": findings,
    }
