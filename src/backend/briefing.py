"""Real-time Mission Control AI Briefing & Telemetry Synthesizer."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from backend.database import WebStore
from backend.github_global import GlobalGithubService
from backend.session_manager import SessionManager


class BriefingService:
    """Computes live mission intelligence, greetings, spoken scripts, and telemetry charts."""

    def __init__(
        self,
        store: WebStore,
        github: GlobalGithubService,
        sessions: SessionManager,
    ) -> None:
        self._store = store
        self._github = github
        self._sessions = sessions

    async def build(self) -> dict[str, Any]:
        prefs = await self._store.get_preferences()
        operator = prefs.operator_name or "Bojan"
        sessions = await self._store.list_sessions(limit=200)
        pending_q = await self._store.list_questions(unresolved_only=True)
        workspaces = await self._store.list_workspaces()
        history = await self._sessions.list_historical_runs(limit=120)

        worktree_count = 0
        for ws in workspaces:
            wts = await self._github.list_worktrees(ws.path)
            worktree_count += max(0, len(wts) - 1)

        active = [s for s in sessions if s.status.value in ("queued", "running", "waiting", "held")]
        finished = [s for s in sessions if s.status.value == "finished"]
        failed = [s for s in sessions if s.status.value == "failed"]
        held = [s for s in sessions if s.status.value == "held"]

        # Combine live sessions + historical .fugue/runs for throughput & completion rate
        hist_finished = sum(1 for h in history if h.state == "finished")
        total_completed_pool = len(finished) + len(failed) + len(history)
        completion_rate = (
            round(((len(finished) + hist_finished) / total_completed_pool) * 100)
            if total_completed_pool > 0
            else 100
        )

        # Flow breakdown across live + historical
        flow_counts: Counter[str] = Counter()
        for s in sessions:
            flow_counts[s.kind.value] += 1
        for h in history:
            key = h.flow if h.flow in ("logic", "unit", "run", "question", "delivery") else "unit"
            flow_counts[key] += 1

        # 7-day activity velocity series
        now_utc = datetime.now(UTC)
        day_buckets: dict[str, int] = {}
        day_order: list[str] = []
        for offset in range(6, -1, -1):
            d = (now_utc - timedelta(days=offset)).strftime("%Y-%m-%d")
            day_buckets[d] = 0
            day_order.append(d)

        for s in sessions:
            day = s.created_at[:10]
            if day in day_buckets:
                day_buckets[day] += 1
        for h in history:
            day = h.modified_at[:10]
            if day in day_buckets:
                day_buckets[day] += 1

        activity_series = [{"date": d, "label": d[5:], "runs": day_buckets[d]} for d in day_order]

        # Skopje time-aware greeting
        try:
            local_now = datetime.now(ZoneInfo("Europe/Skopje"))
        except Exception:
            local_now = datetime.now().astimezone()
        hour = local_now.hour
        if 5 <= hour < 12:
            greeting = f"Good morning, {operator}."
            salutation = "Morning systems check complete."
        elif 12 <= hour < 18:
            greeting = f"Good afternoon, {operator}."
            salutation = "Midday tactical telemetry synchronized."
        elif 18 <= hour < 23:
            greeting = f"Good evening, {operator}."
            salutation = "Evening command nexus online."
        else:
            greeting = f"Burning the midnight oil, {operator}."
            salutation = "Late-night orbital telemetry active."

        # Build executive summary & highlights
        highlights: list[dict[str, str]] = []
        if pending_q:
            highlights.append(
                {
                    "label": "Decisions Awaiting You",
                    "detail": f"{len(pending_q)} checkpoint(s) blocked on operator selection.",
                    "severity": "warn",
                }
            )
        else:
            highlights.append(
                {
                    "label": "Decision Queue Clear",
                    "detail": "Zero blocked checkpoints across all active flows.",
                    "severity": "ok",
                }
            )

        if active:
            agents_running = sum(len(s.active_agents) for s in active)
            highlights.append(
                {
                    "label": "Live Agent Fleet",
                    "detail": (
                        f"{len(active)} active session(s) running with "
                        f"{agents_running} active agent thread(s)."
                    ),
                    "severity": "info",
                }
            )
        else:
            highlights.append(
                {
                    "label": "Fleet Standing By",
                    "detail": (
                        f"{len(workspaces)} local workspace(s) and {len(history)} archived runs "
                        "indexed and ready."
                    ),
                    "severity": "info",
                }
            )

        if held:
            highlights.append(
                {
                    "label": "Held Work Agents",
                    "detail": f"{len(held)} session(s) paused for your direct steering.",
                    "severity": "warn",
                }
            )
        elif worktree_count > 0:
            highlights.append(
                {
                    "label": "Isolated Worktrees",
                    "detail": f"{worktree_count} active Git worktree(s) across your workspaces.",
                    "severity": "ok",
                }
            )

        _, token_source = self._github.resolve_token()
        github_connected = token_source != "none"
        highlights.append(
            {
                "label": "Global GitHub Uplink",
                "detail": (
                    f"Authenticated via {token_source} across repos and Projects v2."
                    if github_connected
                    else "Offline — connect a token in 06 System to unlock all repos & Projects."
                ),
                "severity": "ok" if github_connected else "warn",
            }
        )

        # Recommended tactical actions
        recommended_actions: list[dict[str, str]] = []
        if pending_q:
            recommended_actions.append(
                {
                    "label": f"Resolve {len(pending_q)} Pending Decision(s)",
                    "directive": "/decisions",
                    "target_page": "orchestrator",
                }
            )
        recommended_actions.extend(
            [
                {
                    "label": "Scan Global GitHub Projects",
                    "directive": "/projects",
                    "target_page": "github",
                },
                {
                    "label": "Launch Parallel M-Analysis (Sim)",
                    "directive": "/analyze Folt-CLI/fugue 402,415 --sim",
                    "target_page": "analysis",
                },
                {
                    "label": "Inspect Active Worktrees",
                    "directive": "/worktrees",
                    "target_page": "orchestrator",
                },
            ]
        )

        # Headline & spoken JARVIS script
        if pending_q:
            headline = (
                f"{len(active)} active session(s) · {len(pending_q)} decision(s) awaiting "
                f"your call across {len(workspaces)} workspace(s)."
            )
        elif active:
            headline = (
                f"{len(active)} active session(s) operating nominally across "
                f"{len(workspaces)} workspace(s) · {completion_rate}% run success."
            )
        else:
            headline = (
                f"All systems nominal · {len(workspaces)} workspace(s), {worktree_count} "
                f"worktree(s), and {len(history)} historical runs indexed."
            )

        spoken_parts = [greeting, salutation]
        if active:
            spoken_parts.append(f"You have {len(active)} active sessions running.")
        else:
            spoken_parts.append(
                f"Your fleet is standing by across {len(workspaces)} local workspaces, "
                f"with {len(history)} recorded runs on file."
            )
        if pending_q:
            first_q = pending_q[0]
            spoken_parts.append(
                f"Attention required: {len(pending_q)} pending decisions are waiting for your "
                f"approval, starting with {first_q.text}."
            )
        else:
            spoken_parts.append("Zero decisions are blocked. Ready for your next directive.")
        spoken_script = " ".join(spoken_parts)

        uplink_text = f"Connected ({token_source})" if github_connected else "Offline"
        summary_markdown = (
            f"**{salutation}**\n\n"
            f"- **Fleet Status:** {len(active)} live / {len(sessions)} web sessions · "
            f"{len(history)} archived CLI/Web runs ({completion_rate}% completion)\n"
            f"- **Decision Queue:** {len(pending_q)} pending · {len(held)} held agents\n"
            f"- **Workspaces & Worktrees:** {len(workspaces)} local repos · "
            f"{worktree_count} active worktrees\n"
            f"- **GitHub Uplink:** {uplink_text}"
        )

        return {
            "generated_at": local_now.isoformat(),
            "operator_name": operator,
            "greeting": greeting,
            "salutation": salutation,
            "headline": headline,
            "spoken_script": spoken_script,
            "summary_markdown": summary_markdown,
            "highlights": highlights,
            "recommended_actions": recommended_actions,
            "kpis": {
                "active_sessions": len(active),
                "total_sessions": len(sessions),
                "completion_rate": completion_rate,
                "pending_decisions": len(pending_q),
                "held_agents": len(held),
                "workspaces": len(workspaces),
                "worktrees": worktree_count,
                "historical_runs": len(history),
                "github_connected": github_connected,
            },
            "flow_breakdown": {
                "logic": flow_counts["logic"],
                "unit": flow_counts["unit"],
                "run": flow_counts["run"],
                "question": flow_counts["question"],
                "delivery": flow_counts["delivery"],
            },
            "activity_series": activity_series,
        }
