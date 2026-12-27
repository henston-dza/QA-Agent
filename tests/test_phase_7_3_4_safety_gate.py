"""Unit tests for Phase 7.3.4 WorkflowRuntimeSafetyGate.

Verifies:
- Safe same-origin navigation approved.
- External domain navigation blocked.
- Dangerous routes blocked (/logout, /delete-account, /admin/destroy).
- Consequential operation keywords blocked (pay, checkout, buy, transfer).
- Form submission mutation blocked when allow_mutations=False, approved when True.
- Cart mutation (add-to-cart) blocked when allow_mutations=False.
- Cloud metadata IP blocked (169.254.169.254).
- Uncertain side effect blocked without explicit authorization.
- Read-only search GET interactions approved.
"""
from __future__ import annotations

import pytest

from qa_agent.core.models import (
    FunctionalAction,
    ReadOnlyAssurance,
    SideEffectClassification,
    SynthesizedWorkflowStep,
    WorkflowStepType,
)
from qa_agent.logic.workflow_execution_engine import WorkflowRuntimeSafetyGate


def _make_step(
    action_type: str,
    selector: str = "",
    value: str = "",
    side_effect: SideEffectClassification = SideEffectClassification.EPHEMERAL_UI,
    read_only_assurance: ReadOnlyAssurance = ReadOnlyAssurance.CONFIRMED_READ_ONLY,
) -> SynthesizedWorkflowStep:
    return SynthesizedWorkflowStep(
        step_id="step_test",
        name="Test Step",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction(action=action_type, selector=selector, value=value),
        side_effect=side_effect.value,
        read_only_assurance=read_only_assurance.value,
    )


def test_safe_same_origin_navigation():
    gate = WorkflowRuntimeSafetyGate(base_url="https://example.com", allow_mutations=False)
    step = _make_step("navigate", value="https://example.com/about")
    safe, reason = gate.evaluate_safety(step, current_url="https://example.com")
    assert safe
    assert "approved" in reason.lower() or "safe" in reason.lower()


def test_external_domain_navigation_blocked():
    gate = WorkflowRuntimeSafetyGate(base_url="https://example.com", allow_mutations=False)
    step = _make_step("navigate", value="https://external-domain.com/page")
    safe, reason = gate.evaluate_safety(step, current_url="https://example.com")
    assert not safe
    assert "cross-origin" in reason.lower() or "blocked" in reason.lower()


def test_cloud_metadata_ip_blocked():
    gate = WorkflowRuntimeSafetyGate(base_url="http://127.0.0.1", allow_mutations=False)
    step = _make_step("navigate", value="http://169.254.169.254/latest/meta-data/")
    safe, reason = gate.evaluate_safety(step, current_url="http://127.0.0.1")
    assert not safe
    assert "metadata" in reason.lower() or "blocked" in reason.lower()


def test_dangerous_routes_blocked():
    gate = WorkflowRuntimeSafetyGate(base_url="https://example.com", allow_mutations=False)
    for dangerous in ["/logout", "/signout", "/delete-account", "/admin/destroy"]:
        step = _make_step("navigate", value=f"https://example.com{dangerous}")
        safe, reason = gate.evaluate_safety(step, current_url="https://example.com")
        assert not safe, f"Route {dangerous} was expected to be blocked"
        assert "dangerous" in reason.lower() or "blocked" in reason.lower()


def test_consequential_keywords_blocked():
    gate = WorkflowRuntimeSafetyGate(base_url="https://example.com", allow_mutations=False)
    for keyword in ["button#pay-now", "#checkout-btn", "button[name=buy]", ".transfer-funds"]:
        step = _make_step("click", selector=keyword)
        safe, reason = gate.evaluate_safety(step, current_url="https://example.com/shop")
        assert not safe, f"Selector {keyword} was expected to be blocked"
        assert "consequential" in reason.lower() or "blocked" in reason.lower()


def test_cart_mutation_blocked_without_mutation_permission():
    gate = WorkflowRuntimeSafetyGate(base_url="https://example.com", allow_mutations=False)
    step = _make_step("click", selector="button.add-to-cart", side_effect=SideEffectClassification.PERSISTENT_MUTATION)
    safe, reason = gate.evaluate_safety(step, current_url="https://example.com/item/1")
    assert not safe
    assert "mutation" in reason.lower() or "cart" in reason.lower()


def test_form_submission_blocked_when_mutations_disallowed():
    gate = WorkflowRuntimeSafetyGate(base_url="https://example.com", allow_mutations=False)
    step = _make_step("click", selector="button[type=submit]", side_effect=SideEffectClassification.PERSISTENT_MUTATION)
    safe, reason = gate.evaluate_safety(step, current_url="https://example.com/contact")
    assert not safe
    assert "mutation" in reason.lower() or "submission" in reason.lower()


def test_form_submission_allowed_when_mutations_authorized():
    gate = WorkflowRuntimeSafetyGate(base_url="https://example.com", allow_mutations=True)
    step = _make_step("click", selector="button[type=submit]", side_effect=SideEffectClassification.PERSISTENT_MUTATION)
    safe, reason = gate.evaluate_safety(step, current_url="https://example.com/contact")
    assert safe
    assert "approved" in reason.lower() or "safe" in reason.lower()


def test_uncertain_side_effect_blocked():
    gate = WorkflowRuntimeSafetyGate(base_url="https://example.com", allow_mutations=False)
    step = _make_step("click", selector="#mystery-button", side_effect=SideEffectClassification.UNCERTAIN_INTERACTION)
    safe, reason = gate.evaluate_safety(step, current_url="https://example.com/dashboard")
    assert not safe
    assert "uncertain" in reason.lower() or "blocked" in reason.lower()


def test_safe_search_interaction_approved():
    gate = WorkflowRuntimeSafetyGate(base_url="https://example.com", allow_mutations=False)
    fill_step = _make_step("fill", selector="input[name=q]", value="documentation", side_effect=SideEffectClassification.EPHEMERAL_UI)
    safe, reason = gate.evaluate_safety(fill_step, current_url="https://example.com/docs")
    assert safe

    click_search = _make_step("click", selector="button.search-submit", side_effect=SideEffectClassification.READ_ONLY_QUERY)
    safe2, reason2 = gate.evaluate_safety(click_search, current_url="https://example.com/docs")
    assert safe2

