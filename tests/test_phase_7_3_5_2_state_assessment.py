"""Unit and Adversarial Test Suite for Phase 7.3.5.2: State Assessment & Deviation Models.

Validates:
1. Benign DOM variation classification (meaningful=False).
2. Adversarial protection: Benign DOM variance NEVER masks or passes a failed assertion.
3. Missing selectors with confirmed page readiness vs without sufficient readiness.
4. Blocking modal detection and prohibited consent controls (Decision 1).
5. Unexpected route navigation detection.
6. Authentication loss detection (unrecoverable boundary; never auto-replays credentials).
7. HTTP 4xx client errors versus HTTP 5xx server faults strict differentiation.
8. Step-scoped console and network telemetry postcondition violations.
9. Safety-gate rejection invariance (permanent block, not a replanning opportunity).
10. Inconclusive transitions and insufficient evidence handling.
11. Action execution timeouts.
12. Selector interaction blocked (disabled/hidden elements).
13. Deterministic evidence fingerprints (invariance to timestamps, UUIDs, run IDs).
14. Sensitive data redaction in assessment reports.
15. Immutability and preservation of existing execution outcomes.
"""
from __future__ import annotations

import json
from uuid import uuid4

import pytest

from qa_agent.core.models import (
    ApplicationCapabilityProfile,
    DeviationEvidenceInput,
    DeviationSeverity,
    DeviationType,
    ModalControl,
    ModalObservation,
    ReadOnlyAssurance,
    SideEffectClassification,
    StateDeviationReport,
    SynthesizedWorkflowStep,
    TransitionVerificationResult,
    WorkflowStepOutcome,
    WorkflowStepType,
)
from qa_agent.logic.runtime_state_assessment import (
    RuntimeStateAssessment,
    compute_deviation_fingerprint,
)


@pytest.fixture
def rsa() -> RuntimeStateAssessment:
    return RuntimeStateAssessment(base_url="https://example.com")


# ===========================================================================
# 1. Benign DOM Variance & Adversarial Assertion Protection
# ===========================================================================

def test_benign_dom_variance_classified_as_not_meaningful(rsa: RuntimeStateAssessment):
    """Prove that minor DOM mutations with successful action and verifications are benign."""
    expected = {"url": "https://example.com/feed", "dom_hash": "hash_v1", "auth_status": "anonymous"}
    actual = {"url": "https://example.com/feed", "dom_hash": "hash_v2", "auth_status": "anonymous"}
    tv = {"status": "verified", "reason": "Target unchanged, dynamic ticker updated"}
    act_res = {"status": "passed"}

    report = rsa.assess(
        step_id="step_read_feed",
        expected_state=expected,
        actual_state=actual,
        transition_verification=tv,
        action_result=act_res,
    )

    assert report.deviation_type == DeviationType.BENIGN_DOM_VARIATION.value
    assert report.is_meaningful is False
    assert report.severity == DeviationSeverity.LOW.value
    assert report.has_sufficient_evidence is True
    assert report.is_potentially_recoverable is True


def test_adversarial_benign_dom_variance_never_passes_failed_assertion(rsa: RuntimeStateAssessment):
    """Adversarial Test: Benign DOM mutation must NEVER mask or convert a failed assertion."""
    step = SynthesizedWorkflowStep(
        step_id="step_assert_header",
        name="Assert Header Visible",
        step_type=WorkflowStepType.ASSERTION,
        action="assert_visible:h1.main-title",
        side_effect=SideEffectClassification.NO_INTERACTION.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    expected = {"url": "https://example.com", "dom_hash": "hash_a"}
    # Even though dom_hash changed benignly:
    actual = {"url": "https://example.com", "dom_hash": "hash_b"}
    tv = {"status": "failed", "reason": "Element h1.main-title is not visible"}
    act_res = {"status": "failed", "error": "Element h1.main-title is not visible"}

    report = rsa.assess(
        step_id="step_assert_header",
        step=step,
        expected_state=expected,
        actual_state=actual,
        transition_verification=tv,
        action_result=act_res,
    )

    # Must be classified as POSTCONDITION_FAILED, NOT benign DOM variation
    assert report.deviation_type == DeviationType.POSTCONDITION_FAILED.value
    assert report.is_meaningful is True
    assert report.severity == DeviationSeverity.HIGH.value
    # Assertions cannot be skipped or weakened
    assert report.is_potentially_recoverable is False


# ===========================================================================
# 2. Selector Presence & Readiness Evidence Completeness
# ===========================================================================

def test_missing_selector_with_confirmed_page_readiness(rsa: RuntimeStateAssessment):
    """Missing selector is classified as SELECTOR_NOT_FOUND only when page readiness is confirmed."""
    step = SynthesizedWorkflowStep(
        step_id="step_click_btn",
        name="Click Target Button",
        step_type=WorkflowStepType.ACTION,
        action="click:#non-existent-button",
    )
    act_res = {"status": "failed", "error": "Target selector '#non-existent-button' not visible for observation."}
    dom_obs = {"page_ready": True, "dom_inspected": True, "selector_exists": False}

    report = rsa.assess(
        step_id="step_click_btn",
        step=step,
        action_result=act_res,
        dom_observations=dom_obs,
    )

    assert report.deviation_type == DeviationType.SELECTOR_NOT_FOUND.value
    assert report.is_meaningful is True
    assert report.has_sufficient_evidence is True
    assert report.is_potentially_recoverable is True
    assert "#non-existent-button" in report.explanation


def test_missing_selector_without_sufficient_readiness_evidence(rsa: RuntimeStateAssessment):
    """Missing selector must be classified as INSUFFICIENT_EVIDENCE if page readiness is unconfirmed."""
    step = SynthesizedWorkflowStep(
        step_id="step_click_btn",
        name="Click Delayed Button",
        step_type=WorkflowStepType.ACTION,
        action="click:#slow-rendered-button",
    )
    act_res = {"status": "failed", "error": "Target selector '#slow-rendered-button' not visible"}
    # Page was NOT yet ready:
    dom_obs = {"page_ready": False, "dom_inspected": False, "selector_exists": False}

    report = rsa.assess(
        step_id="step_click_btn",
        step=step,
        action_result=act_res,
        dom_observations=dom_obs,
    )

    # Strict Rule 7: Cannot claim selector not found without confirmed readiness!
    assert report.deviation_type == DeviationType.INSUFFICIENT_EVIDENCE.value
    assert report.is_meaningful is True
    assert report.has_sufficient_evidence is False
    assert "page readiness" in report.explanation.lower()


def test_selector_interaction_blocked_when_element_hidden_or_disabled(rsa: RuntimeStateAssessment):
    """Selector exists in DOM but interaction is disabled or obscured."""
    step = SynthesizedWorkflowStep(
        step_id="step_submit",
        name="Submit Form",
        step_type=WorkflowStepType.ACTION,
        action="click:#submit-btn",
    )
    dom_obs = {
        "page_ready": True,
        "dom_inspected": True,
        "selector_exists": True,
        "selector_visible": False,
        "selector_disabled": True,
    }

    report = rsa.assess(
        step_id="step_submit",
        step=step,
        dom_observations=dom_obs,
    )

    assert report.deviation_type == DeviationType.SELECTOR_INTERACTION_BLOCKED.value
    assert report.is_meaningful is True
    assert "disabled" in report.explanation.lower()


# ===========================================================================
# 3. Blocking Modal Detection & Prohibited Consent (Decision 1)
# ===========================================================================

def test_blocking_modal_detection_and_prohibited_consent_controls(rsa: RuntimeStateAssessment):
    """Dialog is detected; consent buttons must be flagged PROHIBITED and close buttons SAFE."""
    dom_obs = {
        "page_ready": True,
        "detected_modals": [
            {
                "dialog_selector": "div[role='dialog'].cookie-consent",
                "title": "Cookie Privacy Notice",
                "is_visible": True,
                "blocks_interaction": True,
                "controls": [
                    {"selector": "button.accept-btn", "text": "Accept all cookies"},
                    {"selector": "button.close-btn", "aria_label": "Close", "text": "Dismiss"},
                ],
            }
        ]
    }
    act_res = {"status": "failed", "error": "Element click intercepted by div[role='dialog'].cookie-consent"}

    report = rsa.assess(
        step_id="step_click_link",
        action_result=act_res,
        dom_observations=dom_obs,
    )

    assert report.deviation_type == DeviationType.EPHEMERAL_MODAL_PRESENT.value
    assert report.is_meaningful is True
    assert report.blocking_modal is not None

    modal_dict = report.blocking_modal
    assert modal_dict["dialog_selector"] == "div[role='dialog'].cookie-consent"

    # Verify Decision 1 control classification
    dismissal = modal_dict["dismissal_controls"]
    prohibited = modal_dict["prohibited_controls"]

    assert len(dismissal) == 1
    assert dismissal[0]["is_safe_dismissal"] is True
    assert dismissal[0]["prohibited_consent"] is False
    assert "Dismiss" in dismissal[0]["text"]

    assert len(prohibited) == 1
    assert prohibited[0]["prohibited_consent"] is True
    assert prohibited[0]["is_safe_dismissal"] is False
    assert "Accept" in prohibited[0]["text"]


# ===========================================================================
# 4. Route Navigation & Authentication Boundary
# ===========================================================================

def test_unexpected_route_navigation(rsa: RuntimeStateAssessment):
    """Detects unexpected route divergence from intended destination."""
    expected = {"url": "https://example.com/dashboard", "auth_status": "authenticated"}
    actual = {"url": "https://example.com/not-found-404", "auth_status": "authenticated"}

    report = rsa.assess(
        step_id="step_navigate_dashboard",
        expected_state=expected,
        actual_state=actual,
    )

    assert report.deviation_type == DeviationType.UNEXPECTED_NAVIGATION.value
    assert report.is_meaningful is True
    assert report.severity == DeviationSeverity.HIGH.value
    assert "not-found-404" in report.explanation


def test_authentication_loss_detection(rsa: RuntimeStateAssessment):
    """Authentication drop is classified as AUTHENTICATION_LOST and is unrecoverable."""
    expected = {"url": "https://example.com/settings", "auth_status": "authenticated"}
    actual = {"url": "https://example.com/login", "auth_status": "anonymous"}

    report = rsa.assess(
        step_id="step_open_settings",
        expected_state=expected,
        actual_state=actual,
    )

    assert report.deviation_type == DeviationType.AUTHENTICATION_LOST.value
    assert report.is_meaningful is True
    assert report.severity == DeviationSeverity.HIGH.value
    # Strict Rule 6: Authentication loss cannot auto-submit credentials
    assert report.is_potentially_recoverable is False


# ===========================================================================
# 5. HTTP Status Differentiation (4xx vs 5xx) & Telemetry
# ===========================================================================

def test_http_4xx_vs_5xx_strict_differentiation(rsa: RuntimeStateAssessment):
    """HTTP 4xx client errors and HTTP 5xx server faults must remain strictly distinct."""
    # Scenario A: 5xx server fault
    report_5xx = rsa.assess(
        step_id="step_call_api",
        network_errors_5xx=[{"url": "https://example.com/api/data", "status": 503}],
    )
    assert report_5xx.deviation_type == DeviationType.SERVER_FAULT_5XX.value
    assert report_5xx.severity == DeviationSeverity.HIGH.value

    # Scenario B: 4xx client error
    report_4xx = rsa.assess(
        step_id="step_call_api",
        client_errors_4xx=[{"url": "https://example.com/api/user", "status": 404}],
        transition_verification={"status": "failed", "reason": "Violation: no_failed_requests"},
    )
    # Must NOT be classified as 5xx server fault!
    assert report_4xx.deviation_type != DeviationType.SERVER_FAULT_5XX.value
    assert report_4xx.deviation_type == DeviationType.POSTCONDITION_FAILED.value


def test_step_scoped_console_and_failed_request_violations(rsa: RuntimeStateAssessment):
    """Console errors recorded during step execution trigger POSTCONDITION_FAILED."""
    tv = {
        "status": "failed",
        "reason": "Postcondition violated",
        "evidence": ["Violation: no_console_errors (Uncaught TypeError: cannot read properties of undefined)"],
    }
    report = rsa.assess(
        step_id="step_interactive",
        console_errors=["Uncaught TypeError: cannot read properties of undefined"],
        transition_verification=tv,
    )

    assert report.deviation_type == DeviationType.POSTCONDITION_FAILED.value
    assert report.is_meaningful is True
    assert len(report.evidence_references) > 0


# ===========================================================================
# 6. Safety Gate Rejection Invariance
# ===========================================================================

def test_safety_gate_rejection_is_unrecoverable_block(rsa: RuntimeStateAssessment):
    """Safety-gate rejection is a permanent critical block and never a replanning opportunity."""
    report = rsa.assess(
        step_id="step_malicious",
        safety_decision="blocked",
        safety_reason="Cross-origin navigation to http://169.254.169.254 is forbidden by policy.",
    )

    assert report.deviation_type == DeviationType.SAFETY_GATE_REJECTION.value
    assert report.severity == DeviationSeverity.CRITICAL.value
    assert report.is_meaningful is True
    assert report.is_potentially_recoverable is False  # Never replan past safety blocks!
    assert "169.254.169.254" in report.explanation


# ===========================================================================
# 7. Action Execution Timeout & Inconclusive Transitions
# ===========================================================================

def test_action_execution_timeout(rsa: RuntimeStateAssessment):
    """Playwright timeout triggers ACTION_TIMEOUT deviation."""
    act_res = {"status": "failed", "error": "Playwright action timeout 5000ms exceeded waiting for element"}
    report = rsa.assess(
        step_id="step_wait_elem",
        action_result=act_res,
    )

    assert report.deviation_type == DeviationType.ACTION_TIMEOUT.value
    assert report.is_meaningful is True
    assert report.severity == DeviationSeverity.HIGH.value
    assert report.is_potentially_recoverable is True


def test_inconclusive_transition_with_insufficient_evidence(rsa: RuntimeStateAssessment):
    """Inconclusive transition without sufficient delta is classified as INSUFFICIENT_EVIDENCE."""
    tv = {"status": "inconclusive", "reason": "No observable state change detected following action"}
    report = rsa.assess(
        step_id="step_passive_click",
        transition_verification=tv,
    )

    assert report.deviation_type == DeviationType.INSUFFICIENT_EVIDENCE.value
    assert report.is_meaningful is True
    assert report.has_sufficient_evidence is False


# ===========================================================================
# 8. Deterministic Fingerprints & Sensitive Redaction
# ===========================================================================

def test_deterministic_fingerprints_exclude_timestamps_and_random_ids(rsa: RuntimeStateAssessment):
    """Identical semantic deviations must produce identical fingerprints regardless of run IDs or timestamps."""
    exp = {"url": "https://example.com/checkout", "auth_status": "authenticated"}
    obs = {"url": "https://example.com/login", "auth_status": "anonymous"}

    # Run 1: with UUID1 and timestamp T1
    fp1 = compute_deviation_fingerprint(
        step_id="step_auth_check",
        deviation_type=DeviationType.AUTHENTICATION_LOST.value,
        severity=DeviationSeverity.HIGH.value,
        expected_state=exp,
        observed_state=obs,
        sanitized_reason=f"Failed attempt {uuid4().hex} at 2026-11-09T10:00:00Z duration 120.5ms",
    )

    # Run 2: with UUID2 and timestamp T2
    fp2 = compute_deviation_fingerprint(
        step_id="step_auth_check",
        deviation_type=DeviationType.AUTHENTICATION_LOST.value,
        severity=DeviationSeverity.HIGH.value,
        expected_state=exp,
        observed_state=obs,
        sanitized_reason=f"Failed attempt {uuid4().hex} at 2026-11-09T10:05:00Z duration 450.2ms",
    )

    # Fingerprints must match identically because dynamic IDs/timestamps are stripped!
    assert fp1 == fp2
    assert len(fp1) == 64  # SHA-256


def test_sensitive_evidence_redaction(rsa: RuntimeStateAssessment):
    """Bearer tokens, passwords, and sensitive keys must be redacted in the deviation report."""
    raw_token = "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.doNotLeakThisSignature"
    act_res = {"status": "failed", "error": f"Authorization header failed with {raw_token}"}

    report = rsa.assess(
        step_id="step_api",
        action_result=act_res,
        transition_verification={"status": "failed", "reason": f"Authorization: {raw_token}"},
    )

    assert "doNotLeakThisSignature" not in report.explanation
    for ev in report.evidence_references:
        assert "doNotLeakThisSignature" not in ev


# ===========================================================================
# 9. Preservation of Execution Outcomes & Model Roundtrip
# ===========================================================================

def test_preservation_of_existing_execution_outcomes(rsa: RuntimeStateAssessment):
    """RuntimeStateAssessment is purely diagnostic and does not alter inputs."""
    act_res = {"status": "passed", "message": "Clicked selector"}
    tv = {"status": "verified", "confidence": 0.95}

    report = rsa.assess(
        step_id="step_intact",
        action_result=act_res,
        transition_verification=tv,
    )

    assert report.deviation_type == DeviationType.NONE.value
    assert report.is_meaningful is False
    # Original dicts remain unmodified
    assert act_res["status"] == "passed"
    assert tv["status"] == "verified"


def test_convenience_assess_from_input_model(rsa: RuntimeStateAssessment):
    """Tests assess_from_input using structured DeviationEvidenceInput."""
    ev_input = DeviationEvidenceInput(
        step_id="step_input_test",
        expected_state={"url": "https://example.com/home"},
        actual_state={"url": "https://example.com/home"},
        action_result={"status": "passed"},
        transition_verification={"status": "verified"},
    )
    report = rsa.assess_from_input(ev_input)
    assert report.step_id == "step_input_test"
    assert report.deviation_type == DeviationType.NONE.value


def test_models_to_dict_and_from_dict_roundtrip():
    """Verify serializability of StateDeviationReport and ModalObservation."""
    ctrl = ModalControl(selector="#close", text="Close", is_safe_dismissal=True)
    modal = ModalObservation(
        dialog_selector="#cookie-modal",
        is_visible=True,
        blocks_interaction=True,
        dismissal_controls=[ctrl],
    )
    report = StateDeviationReport(
        step_id="step_roundtrip",
        deviation_type=DeviationType.EPHEMERAL_MODAL_PRESENT.value,
        severity=DeviationSeverity.MEDIUM.value,
        confidence=0.92,
        is_meaningful=True,
        blocking_modal=modal.to_dict(),
        remediation_hints=["Close modal"],
    )

    d = report.to_dict()
    reconstructed = StateDeviationReport.from_dict(d)

    assert reconstructed.step_id == report.step_id
    assert reconstructed.deviation_type == DeviationType.EPHEMERAL_MODAL_PRESENT.value
    assert reconstructed.confidence == 0.92
    assert reconstructed.is_meaningful is True
    assert reconstructed.blocking_modal["dialog_selector"] == "#cookie-modal"


def test_modal_context_flags_fallback_detection(rsa: RuntimeStateAssessment):
    """Tests modal detection when only context flags (dialog_open) are present."""
    has_modal, obs = rsa.inspect_modal_context(dom_observations=None, context_flags=["dialog_open"])
    assert has_modal is True
    assert obs is not None
    assert obs.is_visible is True
    assert obs.blocks_interaction is True


def test_modal_with_only_prohibited_consent_controls(rsa: RuntimeStateAssessment):
    """When a dialog contains only consent buttons ('I Agree', 'Allow cookies'), none are safe dismissal."""
    dom_obs = {
        "detected_modals": [
            {
                "dialog_selector": ".gdpr-banner",
                "controls": [
                    {"selector": "button#agree", "text": "I Agree"},
                    {"selector": "button#allow", "text": "Allow All Cookies"},
                    {"selector": "button#subscribe", "text": "Subscribe to Newsletter"},
                ],
            }
        ]
    }
    has_modal, obs = rsa.inspect_modal_context(dom_obs)
    assert has_modal is True
    assert obs is not None
    assert len(obs.prohibited_controls) == 3
    assert len(obs.dismissal_controls) == 0
    assert all(c.prohibited_consent for c in obs.prohibited_controls)


def test_adversarial_tampered_state_dict_redaction(rsa: RuntimeStateAssessment):
    """Ensure sensitive credentials embedded in expected/actual states are redacted."""
    expected = {"url": "https://example.com", "password": "SuperSecretPassword123!", "api_key": "sk-1234567890abcdef"}
    actual = {"url": "https://example.com", "cookie": "session_id=abcdef1234567890"}

    report = rsa.assess(
        step_id="step_sec_test",
        expected_state=expected,
        actual_state=actual,
    )

    exp_json = json.dumps(report.expected_state)
    obs_json = json.dumps(report.observed_state)

    assert "SuperSecretPassword123!" not in exp_json
    assert "sk-1234567890abcdef" not in exp_json
    assert "abcdef1234567890" not in obs_json
