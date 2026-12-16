"""Unit tests for `fugue.core.decisions` (readiness, selection, and SHA-bound approvals)."""

from __future__ import annotations

import pytest

from fugue.core.decisions import (
    ApprovalBindingError,
    DecisionOption,
    DecisionPolicyError,
    DecisionRecord,
    PullRequestReadinessInput,
    ReadinessError,
    SelectionError,
    WorkItemReadinessInput,
    bind_merge_approval,
    evaluate_pr_readiness,
    evaluate_work_item_readiness,
    resolve_decision,
    validate_selection,
    verify_merge_approval,
)

HEAD_A = "9eb5e20f4a1c"
HEAD_B = "7741a0bc91de"


def _ready_pr(**overrides: object) -> PullRequestReadinessInput:
    base: dict[str, object] = {
        "pr_number": 421,
        "state": "open",
        "draft": False,
        "base_branch": "develop",
        "expected_base_branch": "develop",
        "head_sha": HEAD_A,
        "mergeable": True,
        "failed_checks": (),
        "blocking_findings": 0,
    }
    base.update(overrides)
    return PullRequestReadinessInput.model_validate(base)


def test_pr_readiness_passes_when_all_gates_clean() -> None:
    result = evaluate_pr_readiness(_ready_pr())
    assert result.ready is True
    assert result.reasons == ()
    assert result.head_sha == HEAD_A


@pytest.mark.parametrize(
    ("overrides", "expected_fragment"),
    [
        ({"state": "closed"}, "no longer open"),
        ({"draft": True}, "draft"),
        ({"base_branch": "main"}, "targets main, expected develop"),
        ({"mergeable": False}, "conflicts"),
        ({"failed_checks": ("ruff", "mypy")}, "failed checks: ruff, mypy"),
        ({"blocking_findings": 2}, "2 unresolved blocking findings"),
    ],
)
def test_pr_readiness_rejects_unready_states(
    overrides: dict[str, object], expected_fragment: str
) -> None:
    result = evaluate_pr_readiness(_ready_pr(**overrides))
    assert result.ready is False
    assert any(expected_fragment in reason for reason in result.reasons)


def test_work_item_readiness_rules() -> None:
    assert (
        evaluate_work_item_readiness(WorkItemReadinessInput(ticket_number=54, size="XS")).ready
        is True
    )

    m_without_selection = evaluate_work_item_readiness(
        WorkItemReadinessInput(ticket_number=425, size="M", has_solution_selection=False)
    )
    assert m_without_selection.ready is False
    assert "solution selection" in m_without_selection.reasons[0]

    m_ready = evaluate_work_item_readiness(
        WorkItemReadinessInput(ticket_number=425, size="M", has_solution_selection=True)
    )
    assert m_ready.ready is True

    blocked = evaluate_work_item_readiness(
        WorkItemReadinessInput(ticket_number=417, size="S", open_blockers=(401, 402))
    )
    assert blocked.ready is False
    assert "#401, #402" in blocked.reasons[0]

    large = evaluate_work_item_readiness(WorkItemReadinessInput(ticket_number=118, size="L"))
    assert large.ready is False
    assert "refined" in large.reasons[0]


def test_validate_selection_matches_id_or_label_and_rejects_invalid() -> None:
    options = (
        DecisionOption(id="opt1", label="Shared policy service", recommended=True),
        DecisionOption(id="opt2", label="Keep wrapper"),
    )
    by_id = validate_selection(options, "opt1", selected_by="developer")
    assert by_id.option_id == "opt1"
    assert by_id.option_label == "Shared policy service"

    by_label = validate_selection(options, "keep wrapper", selected_by="developer")
    assert by_label.option_id == "opt2"

    with pytest.raises(SelectionError, match="not a valid option"):
        validate_selection(options, "opt99")

    with pytest.raises(SelectionError, match="No selectable options"):
        validate_selection((), "opt1")


def test_merge_approval_binding_and_sha_invalidation() -> None:
    binding = bind_merge_approval(_ready_pr(), expected_head_sha=HEAD_A, approved_by="developer")
    assert binding.approved_head_sha == HEAD_A
    assert binding.base_branch == "develop"

    ok = verify_merge_approval(
        binding,
        current_head_sha=HEAD_A,
        current_base_branch="develop",
        pr_state="open",
    )
    assert ok.valid is True
    assert ok.reasons == ()

    moved = verify_merge_approval(
        binding,
        current_head_sha=HEAD_B,
        current_base_branch="develop",
        pr_state="open",
    )
    assert moved.valid is False
    assert HEAD_A in moved.reasons[0]
    assert HEAD_B in moved.reasons[0]

    retargeted = verify_merge_approval(
        binding,
        current_head_sha=HEAD_A,
        current_base_branch="main",
        pr_state="open",
    )
    assert retargeted.valid is False
    assert "targets main, approved base was develop" in retargeted.reasons[0]

    with pytest.raises(ApprovalBindingError, match="head commit changed"):
        bind_merge_approval(_ready_pr(head_sha=HEAD_B), expected_head_sha=HEAD_A)

    with pytest.raises(ReadinessError, match="blocking finding"):
        bind_merge_approval(_ready_pr(blocking_findings=1), expected_head_sha=HEAD_A)


def test_resolve_decision_lifecycle_and_double_resolution_guard() -> None:
    merge_decision = DecisionRecord(
        id="dec-merge-402",
        run_id="run-402",
        repo="Folt-CLI/fugue",
        ticket_number=402,
        kind="merge_approval",
        stage="merge",
        asked_by="delivery",
        prompt="Approve merge of PR #421 into develop?",
        options=(
            DecisionOption(id="approve_sha", label=f"Approve merge @ {HEAD_A}", recommended=True),
            DecisionOption(id="hold_pr", label="Hold PR open"),
        ),
        head_sha=HEAD_A,
        pr_number=421,
        base_branch="develop",
    )

    with pytest.raises(ApprovalBindingError):
        resolve_decision(merge_decision, choice="approve_sha", expected_head_sha=HEAD_B)

    outcome = resolve_decision(merge_decision, choice="approve_sha", expected_head_sha=HEAD_A)
    assert outcome.declined is False
    assert outcome.decision.resolved is True
    assert outcome.approval_binding is not None
    assert outcome.approval_binding.approved_head_sha == HEAD_A

    with pytest.raises(DecisionPolicyError, match="already resolved"):
        resolve_decision(outcome.decision, choice="hold_pr")

    held = resolve_decision(merge_decision, choice="hold_pr")
    assert held.declined is True
    assert held.approval_binding is None
