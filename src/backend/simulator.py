"""Interactive Simulation Sandbox flows using real `fugue.core.reporting` events and questions.

Lets the operator test parallel M-ticket analyses, S-unit work, Full Batch Runs, interactive
Ask/Select/Form decisions, agent holds, and Orchestrator telemetry without mutating GitHub.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from backend.models import SessionKind
from backend.reporter import WebReporter
from fugue.core.reporting import (
    AgentFinished,
    AgentStarted,
    Ask,
    Form,
    Message,
    OutlineChanged,
    Output,
    PartFinished,
    PartStarted,
    PlannedStep,
    PullRequestReady,
    RunFinished,
    RunStarted,
    Select,
    StepFinished,
    StepStarted,
    WorktreeReady,
)
from fugue.core.reporting.questions import DECISION, PERMISSION
from fugue.models import PullRequest


async def run_simulated_flow(
    kind: SessionKind,
    repo: str,
    ticket_number: int,
    ticket_title: str,
    reporter: WebReporter,
    *,
    auto: bool = False,
) -> None:
    """Drive a realistic Fugue workflow emitting authentic `fugue.core.reporting` events."""
    title = ticket_title or f"Simulated {kind.value.upper()} workflow for #{ticket_number}"
    await reporter.report(RunStarted(subject=f"{repo}#{ticket_number}"))

    if kind is SessionKind.LOGIC:
        await _simulate_logic(repo, ticket_number, title, reporter, auto=auto)
    elif kind is SessionKind.UNIT:
        await _simulate_unit(repo, ticket_number, title, reporter, auto=auto)
    elif kind is SessionKind.RUN:
        await _simulate_full_run(repo, ticket_number, title, reporter, auto=auto)
    elif kind is SessionKind.QUESTION:
        await _simulate_question(repo, ticket_number, title, reporter)
    else:
        await _simulate_delivery(repo, ticket_number, title, reporter, auto=auto)

    await reporter.report(RunFinished())


async def _simulate_logic(
    repo: str, number: int, title: str, reporter: WebReporter, *, auto: bool
) -> None:
    outline = (
        PlannedStep(name="Read ticket"),
        PlannedStep(name="Validate M readiness"),
        PlannedStep(name="Analyse architecture", parts=("scan codebase", "draft versions")),
        PlannedStep(name="Select solution"),
        PlannedStep(name="Delegate units", parts=("split tasks", "link blockers")),
    )
    await reporter.report(OutlineChanged(steps=outline))

    await reporter.report(StepStarted(step="Read ticket"))
    await asyncio.sleep(0.4)
    await reporter.report(Message(text=f"Loaded {repo}#{number}: {title}"))
    await reporter.report(StepFinished(step="Read ticket", detail=f"#{number} (Feature / M)"))

    await reporter.report(StepStarted(step="Validate M readiness"))
    await asyncio.sleep(0.3)
    await reporter.report(StepFinished(step="Validate M readiness", detail="Status S0 -> S1"))

    await reporter.report(StepStarted(step="Analyse architecture"))
    await reporter.report(AgentStarted(agent="logic", role="logic"))
    await reporter.report(PartStarted(step="Analyse architecture", part="scan codebase"))
    await asyncio.sleep(0.5)
    await reporter.report(
        Output(
            stream="ai",
            agent="logic",
            text=(
                f"Inspecting repository `{repo}` modules, interfaces, "
                f"and test boundaries for #{number}..."
            ),
        )
    )
    await asyncio.sleep(0.6)
    await reporter.report(PartFinished(step="Analyse architecture", part="scan codebase", ok=True))
    await reporter.report(PartStarted(step="Analyse architecture", part="draft versions"))
    await reporter.report(
        Output(
            stream="ai",
            agent="logic",
            text=(
                "Synthesized 2 candidate architectures:\n"
                "- **Version 1 (Recommended)**: Clean adapter boundary, zero breaking changes.\n"
                "- **Version 2**: Full event-sourced refactor with migration script."
            ),
        )
    )
    await asyncio.sleep(0.5)
    await reporter.report(PartFinished(step="Analyse architecture", part="draft versions", ok=True))
    await reporter.report(AgentFinished(agent="logic"))
    await reporter.report(StepFinished(step="Analyse architecture", detail="2 versions proposed"))

    await reporter.report(StepStarted(step="Select solution"))
    choice = await reporter.ask(
        Ask(
            text=f"Select the architecture version for {repo}#{number} ({title})",
            body=(
                "### Version 1 — Minimal Adapter Boundary (Recommended)\n"
                "- Preserves existing core contracts\n"
                "- Splits cleanly into 3 independent S/XS units\n\n"
                "### Version 2 — Full Event-Sourced Refactor\n"
                "- Higher throughput, touches 14 files\n"
                "- Requires schema migration unit first"
            ),
            options=("Version 1 (Recommended)", "Version 2 — Full Refactor", "Revise analysis"),
            default="Version 1 (Recommended)",
            other="Custom constraint or note",
            tags=(DECISION,),
            asked_by="logic",
        )
    )
    await reporter.report(
        StepFinished(step="Select solution", detail=f"Selected: {choice.text or 'Version 1'}")
    )

    await reporter.report(StepStarted(step="Delegate units"))
    await reporter.report(AgentStarted(agent="delegator", role="delegator"))
    await reporter.report(PartStarted(step="Delegate units", part="split tasks"))
    await asyncio.sleep(0.5)
    await reporter.report(
        Output(
            stream="ai",
            agent="delegator",
            text=(
                f"Decomposed #{number} into 3 executable units:\n"
                f"1. Task #{number + 101} (S): Core adapter implementation\n"
                f"2. Test #{number + 102} (XS): Contract & edge-case tests\n"
                f"3. Documentation #{number + 103} (XS): Update glossary & operator guide"
            ),
        )
    )
    await reporter.report(PartFinished(step="Delegate units", part="split tasks", ok=True))
    await reporter.report(PartStarted(step="Delegate units", part="link blockers"))
    await asyncio.sleep(0.4)
    if not auto:
        await reporter.ask(
            Ask(
                text=f"Publish the 3 derived unit tickets for {repo}#{number}?",
                body="Units will be linked as sub-issues under the M ticket.",
                options=("yes", "no"),
                default="yes",
                tags=(PERMISSION,),
                asked_by="delegator",
            )
        )
    await reporter.report(PartFinished(step="Delegate units", part="link blockers", ok=True))
    await reporter.report(AgentFinished(agent="delegator"))
    await reporter.report(StepFinished(step="Delegate units", detail="3 units ready"))


async def _simulate_unit(
    repo: str, number: int, title: str, reporter: WebReporter, *, auto: bool
) -> None:
    outline = (
        PlannedStep(name="Read ticket"),
        PlannedStep(name="Prepare worktree"),
        PlannedStep(name="Plan unit"),
        PlannedStep(name="Implement unit"),
        PlannedStep(name="Verify gates", parts=("ruff format", "ruff check", "mypy", "pytest")),
        PlannedStep(name="Review pull request"),
    )
    await reporter.report(OutlineChanged(steps=outline))

    await reporter.report(StepStarted(step="Read ticket"))
    await asyncio.sleep(0.3)
    await reporter.report(StepFinished(step="Read ticket", detail=f"#{number} (Task / S)"))

    await reporter.report(StepStarted(step="Prepare worktree"))
    branch = f"task/{number}-sim-unit"
    wt_path = f".worktrees/{branch}"
    await asyncio.sleep(0.4)
    await reporter.report(
        WorktreeReady(path=wt_path, branch=branch, base="develop", new_branch=True, reused=False)
    )
    await reporter.report(StepFinished(step="Prepare worktree", detail=branch))

    await reporter.report(StepStarted(step="Plan unit"))
    await reporter.report(AgentStarted(agent="plan", role="plan"))
    await asyncio.sleep(0.5)
    await reporter.report(
        Output(
            stream="ai",
            agent="plan",
            text=f"Drafted execution plan for #{number} ({title}): 2 source files, 1 test suite.",
        )
    )
    await reporter.report(AgentFinished(agent="plan"))
    await reporter.report(StepFinished(step="Plan unit", detail="Plan approved"))

    if not auto:
        await reporter.ask(
            Ask(
                text=f"Proceed to implementation on worktree `{branch}`?",
                body=(
                    "Implementation agent will edit scoped files and run local verification gates."
                ),
                options=("yes", "no"),
                default="yes",
                tags=(PERMISSION,),
                asked_by="implementer",
            )
        )

    await reporter.report(StepStarted(step="Implement unit"))
    await reporter.report(AgentStarted(agent="implementer", role="implementation"))
    await asyncio.sleep(0.6)
    await reporter.report(
        Output(
            stream="ai",
            agent="implementer",
            text="Applied structured changes across allowed scope and added unit tests.",
        )
    )
    await reporter.report(AgentFinished(agent="implementer"))
    await reporter.report(StepFinished(step="Implement unit", detail="3 files modified"))

    await reporter.report(StepStarted(step="Verify gates"))
    for gate in ("ruff format", "ruff check", "mypy", "pytest"):
        await reporter.report(PartStarted(step="Verify gates", part=gate))
        await asyncio.sleep(0.25)
        await reporter.report(Output(stream="stdout", text=f"[{gate}] passed cleanly (0 errors)"))
        await reporter.report(PartFinished(step="Verify gates", part=gate, ok=True, detail="pass"))
    await reporter.report(StepFinished(step="Verify gates", detail="4/4 gates green"))

    await reporter.report(StepStarted(step="Review pull request"))
    await reporter.report(
        PullRequestReady(
            pull=PullRequest(
                number=number + 500,
                title=f"Task[#{number}]: {title}",
                body="Automated Fugue delivery PR.",
                state="open",
                head=branch,
                base="develop",
                sha="a1b2c3d4e5f6",
                author="fugue-operator",
                updated_at=datetime.now(UTC),
                url=f"https://github.com/{repo}/pull/{number + 500}",
            )
        )
    )
    await reporter.report(AgentStarted(agent="reviewer", role="reviewer"))
    await asyncio.sleep(0.5)
    await reporter.report(
        Output(
            stream="ai", agent="reviewer", text="Read-only review complete: No blocking findings."
        )
    )
    await reporter.report(AgentFinished(agent="reviewer"))
    await reporter.report(StepFinished(step="Review pull request", detail="Clean review"))


async def _simulate_full_run(
    repo: str, number: int, title: str, reporter: WebReporter, *, auto: bool
) -> None:
    outline = (
        PlannedStep(name="Read M ticket"),
        PlannedStep(name="Pick batch", parts=("unit 1", "unit 2", "unit 3")),
        PlannedStep(name="Plan batch"),
        PlannedStep(name="Build batch", parts=("implement", "verify gates")),
        PlannedStep(name="Review batch"),
        PlannedStep(name="Deliver pull request"),
    )
    await reporter.report(OutlineChanged(steps=outline))

    await reporter.report(StepStarted(step="Read M ticket"))
    await asyncio.sleep(0.3)
    await reporter.report(StepFinished(step="Read M ticket", detail=f"{repo}#{number}"))

    await reporter.report(StepStarted(step="Pick batch"))
    for u in ("unit 1", "unit 2", "unit 3"):
        await reporter.report(PartStarted(step="Pick batch", part=u))
        await asyncio.sleep(0.2)
        await reporter.report(PartFinished(step="Pick batch", part=u, ok=True))
    await reporter.report(StepFinished(step="Pick batch", detail="3 eligible units selected"))

    await reporter.report(StepStarted(step="Plan batch"))
    await reporter.report(AgentStarted(agent="plan-batch", role="plan"))
    await asyncio.sleep(0.5)
    await reporter.report(
        Output(
            stream="ai",
            agent="plan-batch",
            text=f"Prepared coordinated batch plan for {repo}#{number} ({title}).",
        )
    )
    await reporter.report(AgentFinished(agent="plan-batch"))
    await reporter.report(StepFinished(step="Plan batch", detail="Batch plan locked"))

    await reporter.report(StepStarted(step="Build batch"))
    await reporter.report(
        WorktreeReady(
            path=f".worktrees/feature/{number}-batch",
            branch=f"feature/{number}-batch",
            base="develop",
            new_branch=True,
            reused=False,
        )
    )
    await reporter.report(AgentStarted(agent="implementer-batch", role="implementation"))
    await reporter.report(PartStarted(step="Build batch", part="implement"))
    await asyncio.sleep(0.6)
    await reporter.report(
        Output(stream="ai", agent="implementer-batch", text="Implemented 3 units across 6 files.")
    )
    await reporter.report(PartFinished(step="Build batch", part="implement", ok=True))
    await reporter.report(PartStarted(step="Build batch", part="verify gates"))
    await asyncio.sleep(0.4)
    await reporter.report(Output(stream="stdout", text="ruff + mypy + pytest + uv build: PASS"))
    await reporter.report(PartFinished(step="Build batch", part="verify gates", ok=True))
    await reporter.report(AgentFinished(agent="implementer-batch"))
    await reporter.report(StepFinished(step="Build batch", detail="All checks passed"))

    await reporter.report(StepStarted(step="Review batch"))
    await reporter.report(AgentStarted(agent="reviewer-batch", role="reviewer"))
    await asyncio.sleep(0.5)
    await reporter.report(
        Output(
            stream="ai",
            agent="reviewer-batch",
            text="Audited full batch diff against M scenarios. Zero blocking findings.",
        )
    )
    await reporter.report(AgentFinished(agent="reviewer-batch"))
    await reporter.report(StepFinished(step="Review batch", detail="Approved"))

    await reporter.report(StepStarted(step="Deliver pull request"))
    await reporter.report(
        PullRequestReady(
            pull=PullRequest(
                number=number + 700,
                title=f"Feature[#{number}]: {title}",
                body="Full batch run delivery.",
                state="open",
                head=f"feature/{number}-batch",
                base="develop",
                sha="deadbeef4242",
                author="fugue-operator",
                updated_at=datetime.now(UTC),
                url=f"https://github.com/{repo}/pull/{number + 700}",
            )
        )
    )
    if not auto:
        await reporter.ask(
            Ask(
                text=f"Authorize merge of PR #{number + 700} at exact head SHA `deadbeef4242`?",
                body="All CI checks and independent read-only review are green.",
                options=("Authorize merge", "Hold PR open"),
                default="Hold PR open",
                tags=(DECISION,),
                asked_by="delivery",
            )
        )
    await reporter.report(StepFinished(step="Deliver pull request", detail="Delivery complete"))


async def _simulate_question(repo: str, number: int, title: str, reporter: WebReporter) -> None:
    await reporter.report(
        OutlineChanged(
            steps=(PlannedStep(name="Open Question"), PlannedStep(name="Interview & Decide"))
        )
    )
    await reporter.report(StepStarted(step="Open Question"))
    await asyncio.sleep(0.25)
    await reporter.report(StepFinished(step="Open Question", detail=f"{repo}#{number}"))
    await reporter.report(StepStarted(step="Interview & Decide"))
    await reporter.report(AgentStarted(agent="question", role="question"))
    await reporter.ask(
        Form(
            text=f"Question #{number} Scoping Decisions ({title})",
            body="Answer these design questions to lock the idea file and derive M tickets.",
            fields=(
                Ask(
                    text="Primary persistence engine?",
                    options=("SQLite WAL (local-first)", "PostgreSQL", "In-memory only"),
                    default="SQLite WAL (local-first)",
                ),
                Select(
                    text="Target interfaces to include in v1?",
                    options=(
                        "Web Command Center",
                        "WebSocket Telemetry",
                        "CLI Bridge",
                        "Mobile HUD",
                    ),
                    selected=("Web Command Center", "WebSocket Telemetry"),
                ),
            ),
            asked_by="question",
        )
    )
    await reporter.report(AgentFinished(agent="question"))
    await reporter.report(StepFinished(step="Interview & Decide", detail="Idea saved"))


async def _simulate_delivery(
    repo: str, number: int, title: str, reporter: WebReporter, *, auto: bool
) -> None:
    await reporter.report(
        OutlineChanged(
            steps=(
                PlannedStep(name="Inspect pull request"),
                PlannedStep(name="Approve merge SHA"),
                PlannedStep(name="Merge & close"),
            )
        )
    )
    await reporter.report(StepStarted(step="Inspect pull request"))
    await asyncio.sleep(0.3)
    await reporter.report(StepFinished(step="Inspect pull request", detail=f"{repo}#{number}"))
    await reporter.report(StepStarted(step="Approve merge SHA"))
    if not auto:
        await reporter.ask(
            Ask(
                text=f"Merge delivery for {repo}#{number} ({title})?",
                options=("Merge now", "Cancel"),
                default="Merge now",
                tags=(DECISION,),
            )
        )
    await reporter.report(StepFinished(step="Approve merge SHA", detail="Approved"))
    await reporter.report(StepStarted(step="Merge & close"))
    await asyncio.sleep(0.3)
    await reporter.report(StepFinished(step="Merge & close", detail="Merged"))
