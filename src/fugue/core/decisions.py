"""Core decision policy: readiness evaluation, solution selection, and SHA-bound approvals.

All decision business rules live in `fugue.core` so CLI flows and web interfaces share one
authoritative implementation. Presentation layers only display decisions and forward inputs.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from fugue.errors import FugueError

DecisionKind = Literal["question", "solution_selection", "merge_approval", "permission"]


class DecisionPolicyError(FugueError):
    """Raised when a readiness, selection, or approval-binding rule is violated."""


class ReadinessError(DecisionPolicyError):
    """Raised when a work item or pull request fails readiness checks."""


class SelectionError(DecisionPolicyError):
    """Raised when a submitted choice does not satisfy selection policy."""


class ApprovalBindingError(DecisionPolicyError):
    """Raised when a merge approval cannot be bound or its bound head SHA is invalid."""


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class DecisionOption(BaseModel):
    """One selectable option presented to the developer on a decision."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    detail: str = ""
    recommended: bool = False


class PullRequestReadinessInput(BaseModel):
    """Facts required to evaluate whether a pull request is ready for merge approval."""

    model_config = ConfigDict(frozen=True)

    pr_number: int = Field(gt=0)
    state: str = "open"
    draft: bool = False
    base_branch: str = Field(min_length=1)
    expected_base_branch: str = Field(min_length=1)
    head_sha: str = Field(min_length=7)
    mergeable: bool | None = True
    failed_checks: tuple[str, ...] = ()
    blocking_findings: int = Field(default=0, ge=0)


class WorkItemReadinessInput(BaseModel):
    """Facts required to evaluate whether a work item is ready to enter implementation."""

    model_config = ConfigDict(frozen=True)

    ticket_number: int = Field(gt=0)
    state: str = "open"
    size: Literal["XS", "S", "M", "L"]
    open_blockers: tuple[int, ...] = ()
    has_solution_selection: bool = False


class ReadinessAssessment(BaseModel):
    """Result of evaluating readiness policy in `fugue.core`."""

    model_config = ConfigDict(frozen=True)

    ready: bool
    reasons: tuple[str, ...] = ()
    head_sha: str | None = None


class SelectionRecord(BaseModel):
    """Authoritative record of a validated option selection."""

    model_config = ConfigDict(frozen=True)

    option_id: str
    option_label: str
    selected_by: str
    selected_at: str


class ApprovalBinding(BaseModel):
    """Merge approval strictly bound to an exact pull request head commit SHA."""

    model_config = ConfigDict(frozen=True)

    pr_number: int = Field(gt=0)
    approved_head_sha: str = Field(min_length=7)
    base_branch: str = Field(min_length=1)
    approved_by: str = Field(min_length=1)
    approved_at: str = Field(min_length=1)


class ApprovalVerification(BaseModel):
    """Result of verifying a recorded merge approval against current PR state."""

    model_config = ConfigDict(frozen=True)

    valid: bool
    reasons: tuple[str, ...] = ()


class DecisionRecord(BaseModel):
    """A single decision item managed by core policy and displayed by any UI."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    repo: str = Field(min_length=1)
    ticket_number: int = Field(gt=0)
    ticket_title: str = ""
    kind: DecisionKind
    stage: str = Field(min_length=1)
    asked_by: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    summary: str = ""
    options: tuple[DecisionOption, ...] = ()
    head_sha: str | None = None
    pr_number: int | None = None
    base_branch: str | None = None
    checks_summary: str | None = None
    review_verdict: str | None = None
    blocking_findings: int = Field(default=0, ge=0)
    failed_checks: tuple[str, ...] = ()
    created_at: str = Field(default_factory=_utc_now_iso)
    resolved: bool = False
    resolution: SelectionRecord | None = None
    approval_binding: ApprovalBinding | None = None


class DecisionResolutionResult(BaseModel):
    """Authoritative outcome produced when resolving a decision through core policy."""

    model_config = ConfigDict(frozen=True)

    decision: DecisionRecord
    declined: bool
    selection: SelectionRecord
    approval_binding: ApprovalBinding | None = None


def evaluate_pr_readiness(pr: PullRequestReadinessInput) -> ReadinessAssessment:
    """Evaluate whether a pull request satisfies merge-readiness rules."""
    reasons: list[str] = []
    if pr.state != "open":
        reasons.append(f"Pull request #{pr.pr_number} is no longer open ({pr.state}).")
    if pr.draft:
        reasons.append(f"Pull request #{pr.pr_number} is still a draft.")
    if pr.base_branch != pr.expected_base_branch:
        reasons.append(
            f"Pull request #{pr.pr_number} targets {pr.base_branch}, "
            f"expected {pr.expected_base_branch}."
        )
    if pr.mergeable is False:
        reasons.append(f"Pull request #{pr.pr_number} has merge conflicts with {pr.base_branch}.")
    if pr.failed_checks:
        names = ", ".join(pr.failed_checks)
        reasons.append(f"Pull request #{pr.pr_number} has failed checks: {names}.")
    if pr.blocking_findings > 0:
        reasons.append(
            f"Pull request #{pr.pr_number} has {pr.blocking_findings} unresolved blocking "
            f"finding{'s' if pr.blocking_findings != 1 else ''}."
        )
    sha = pr.head_sha.strip()
    if not sha:
        reasons.append(f"Pull request #{pr.pr_number} is missing a head commit SHA.")
    return ReadinessAssessment(ready=not reasons, reasons=tuple(reasons), head_sha=sha or None)


def evaluate_work_item_readiness(item: WorkItemReadinessInput) -> ReadinessAssessment:
    """Evaluate whether a work item is ready to begin implementation."""
    reasons: list[str] = []
    if item.state != "open":
        reasons.append(f"Work item #{item.ticket_number} is not open ({item.state}).")
    if item.open_blockers:
        refs = ", ".join(f"#{n}" for n in item.open_blockers)
        reasons.append(f"Work item #{item.ticket_number} is blocked by open prerequisites: {refs}.")
    if item.size == "M" and not item.has_solution_selection:
        reasons.append(
            f"Work item #{item.ticket_number} (Size M) requires a recorded solution selection "
            "before implementation."
        )
    if item.size == "L":
        reasons.append(
            f"Work item #{item.ticket_number} (Size L) must be refined before implementation."
        )
    return ReadinessAssessment(ready=not reasons, reasons=tuple(reasons))


def validate_selection(
    options: tuple[DecisionOption, ...],
    choice: str,
    *,
    selected_by: str = "developer",
    selected_at: str | None = None,
) -> SelectionRecord:
    """Match and validate a submitted choice against the allowed decision options."""
    if not options:
        raise SelectionError("No selectable options are defined for this decision.")
    needle = choice.strip()
    if not needle:
        raise SelectionError("A non-empty choice is required.")

    matched: DecisionOption | None = None
    for option in options:
        if needle == option.id or needle.casefold() == option.label.casefold():
            matched = option
            break
    if matched is None:
        allowed = ", ".join(option.id for option in options)
        raise SelectionError(f"Choice {choice!r} is not a valid option (allowed: {allowed}).")

    return SelectionRecord(
        option_id=matched.id,
        option_label=matched.label,
        selected_by=selected_by,
        selected_at=selected_at or _utc_now_iso(),
    )


def bind_merge_approval(
    pr: PullRequestReadinessInput,
    *,
    expected_head_sha: str | None = None,
    approved_by: str = "developer",
    approved_at: str | None = None,
) -> ApprovalBinding:
    """Verify PR readiness and bind a merge approval strictly to the exact head commit SHA."""
    readiness = evaluate_pr_readiness(pr)
    if not readiness.ready:
        raise ReadinessError("; ".join(readiness.reasons))

    current_sha = pr.head_sha.strip()
    if expected_head_sha is not None and expected_head_sha.strip() != current_sha:
        raise ApprovalBindingError(
            f"Pull request #{pr.pr_number} head commit changed from "
            f"{expected_head_sha.strip()} to {current_sha}; approval cannot be bound."
        )

    return ApprovalBinding(
        pr_number=pr.pr_number,
        approved_head_sha=current_sha,
        base_branch=pr.base_branch,
        approved_by=approved_by,
        approved_at=approved_at or _utc_now_iso(),
    )


def verify_merge_approval(
    binding: ApprovalBinding,
    *,
    current_head_sha: str,
    current_base_branch: str,
    pr_state: str = "open",
) -> ApprovalVerification:
    """Verify a previously recorded merge approval against the current PR head and base."""
    reasons: list[str] = []
    if pr_state != "open":
        reasons.append(f"Pull request #{binding.pr_number} is no longer open ({pr_state}).")
    if current_head_sha.strip() != binding.approved_head_sha:
        reasons.append(
            f"Pull request #{binding.pr_number} head changed from "
            f"{binding.approved_head_sha} to {current_head_sha.strip()}; approval invalidated."
        )
    if current_base_branch != binding.base_branch:
        reasons.append(
            f"Pull request #{binding.pr_number} targets {current_base_branch}, "
            f"approved base was {binding.base_branch}; approval invalidated."
        )
    return ApprovalVerification(valid=not reasons, reasons=tuple(reasons))


def _is_decline_choice(option_id: str, option_label: str) -> bool:
    tokens = f"{option_id} {option_label}".casefold()
    return any(word in tokens for word in ("hold", "decline", "reject", "cancel"))


def resolve_decision(
    decision: DecisionRecord,
    *,
    choice: str,
    expected_head_sha: str | None = None,
    actor: str = "developer",
) -> DecisionResolutionResult:
    """Apply core decision policy to resolve a pending decision.

    - Prevents double resolution.
    - Validates choice against `decision.options`.
    - For approving a `merge_approval`, enforces PR readiness and exact head-SHA binding.
    """
    if decision.resolved:
        raise DecisionPolicyError(f"Decision {decision.id!r} is already resolved.")

    selection = validate_selection(decision.options, choice, selected_by=actor)
    declined = _is_decline_choice(selection.option_id, selection.option_label)
    approval_binding: ApprovalBinding | None = None

    if decision.kind == "merge_approval" and not declined:
        if decision.pr_number is None or not decision.head_sha:
            raise ApprovalBindingError(
                f"Merge approval decision {decision.id!r} is missing PR number or head commit SHA."
            )
        base_branch = decision.base_branch or "develop"
        pr_input = PullRequestReadinessInput(
            pr_number=decision.pr_number,
            state="open",
            draft=False,
            base_branch=base_branch,
            expected_base_branch=base_branch,
            head_sha=decision.head_sha,
            mergeable=True,
            failed_checks=decision.failed_checks,
            blocking_findings=decision.blocking_findings,
        )
        approval_binding = bind_merge_approval(
            pr_input,
            expected_head_sha=expected_head_sha,
            approved_by=actor,
        )

    updated = decision.model_copy(
        update={
            "resolved": True,
            "resolution": selection,
            "approval_binding": approval_binding,
        }
    )
    return DecisionResolutionResult(
        decision=updated,
        declined=declined,
        selection=selection,
        approval_binding=approval_binding,
    )
