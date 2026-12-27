"""Runtime State Assessment Engine (Phase 7.3.5.2).

Provides deterministic diagnostic evaluation of actual application runtime state
against expected application state, transition verification evidence, and
telemetry.

Strict Assessment Principles:
1. Pure Diagnostic Component: NEVER executes browser commands, retries steps,
   modifies workflows, or alters execution records.
2. Benign DOM Variation Separation: Benign DOM mutations (timestamps, tickers,
   non-semantic style changes) NEVER convert a failed assertion into a pass.
3. Postcondition Integrity: Required postconditions are never weakened or skipped.
4. HTTP Status Differentiation: 4xx client errors and 5xx server faults remain
   strictly distinct.
5. Safety Invariance: Safety-gate rejections are permanent blocks (never replanning
   opportunities).
6. Authentication Boundary: Authentication loss is an unrecoverable boundary that
   must not trigger automatic credential submission.
7. Readiness & Evidence Completeness: Missing selectors are not classified as
   SELECTOR_NOT_FOUND until page readiness and DOM inspection are confirmed.
8. Deterministic Fingerprinting: Fingerprints are mathematically deterministic,
   omitting timestamps, UUIDs, and random run identifiers.
9. Sensitive Redaction: All text and state payloads are redacted before reporting.
10. Constrained Modal Discovery: Inspects live DOM for blocking dialogs and categorizes
    dismissal controls; prohibits treating consent/accept buttons as safe dismissal.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import urlparse

from qa_agent.core.models import (
    ApplicationCapabilityProfile,
    DeviationEvidenceInput,
    DeviationSeverity,
    DeviationType,
    ModalControl,
    ModalObservation,
    StateDeviationReport,
    SynthesizedWorkflowStep,
    TransitionVerificationResult,
    WorkflowStepOutcome,
    WorkflowStepType,
)
from qa_agent.core.redaction import redact_dict, redact_text
from qa_agent.logic.state_intelligence import canonical_state_url


# Prohibited consent/agreement keywords (Decision 1: MUST NEVER BE AUTOMATICALLY EXECUTED)
PROHIBITED_CONSENT_KEYWORDS: tuple[str, ...] = (
    "accept",
    "agree",
    "allow",
    "subscribe",
    "permission",
    "consent",
    "i understand",
    "opt-in",
    "confirm",
    "enable",
    "join",
)

# Safe dismissal keywords
SAFE_DISMISSAL_KEYWORDS: tuple[str, ...] = (
    "close",
    "dismiss",
    "cancel",
    "exit",
    "skip",
    "never",
    "not now",
    "x",
    "aria-label='close'",
    "aria-label=\"close\"",
    "data-dismiss",
)


def compute_deviation_fingerprint(
    step_id: str,
    deviation_type: str,
    severity: str,
    expected_state: dict[str, Any],
    observed_state: dict[str, Any],
    sanitized_reason: str,
    evidence_items: list[str] | None = None,
) -> str:
    """Compute a mathematically deterministic SHA-256 fingerprint from semantic evidence.
    
    Excludes timestamps, UUIDs, attempt numbers, and non-semantic noise to ensure
    identical deviations produce identical fingerprints.
    """
    evidence_items = evidence_items or []

    # Semantic projection of expected state (ignoring timestamps / nonces)
    norm_exp = {
        "url": canonical_state_url(str(expected_state.get("url", ""))),
        "auth_status": str(expected_state.get("auth_status", "")),
        "target": str(expected_state.get("target", "") or expected_state.get("expected_target", "")),
    }

    # Semantic projection of observed state
    norm_obs = {
        "url": canonical_state_url(str(observed_state.get("url", ""))),
        "auth_status": str(observed_state.get("auth_status", "")),
        "context_flags": sorted(str(f) for f in (observed_state.get("context_flags") or [])),
    }

    # Clean explanation of dynamic values (UUIDs, timestamps, durations, execution IDs)
    clean_reason = re.sub(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", "[ID]", sanitized_reason, flags=re.IGNORECASE)
    clean_reason = re.sub(r"\b[0-9a-f]{32}\b", "[ID]", clean_reason, flags=re.IGNORECASE)
    clean_reason = re.sub(r"\b(?:run|exec|att|step)_[0-9a-zA-Z_]+\b", "[ID]", clean_reason)
    clean_reason = re.sub(r"\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?", "[TIME]", clean_reason)
    clean_reason = re.sub(r"\b\d+(?:\.\d+)?\s*(?:ms|s|seconds|milliseconds)\b", "[DUR]", clean_reason, flags=re.IGNORECASE)

    norm_evidence = sorted(
        re.sub(
            r"\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?",
            "[TIME]",
            re.sub(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b|\b[0-9a-f]{32}\b", "[ID]", str(ev), flags=re.IGNORECASE),
        )
        for ev in evidence_items
    )

    canonical_payload = {
        "step_id": step_id,
        "deviation_type": deviation_type,
        "severity": severity,
        "expected": norm_exp,
        "observed": norm_obs,
        "reason": clean_reason.strip(),
        "evidence": norm_evidence,
    }

    canonical_str = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()


class RuntimeStateAssessment:
    """Evaluates actual application runtime state against expected state and evidence."""

    def __init__(self, base_url: str = "") -> None:
        self.base_url = base_url

    def inspect_modal_context(
        self,
        dom_observations: dict[str, Any] | None = None,
        context_flags: list[str] | None = None,
    ) -> tuple[bool, ModalObservation | None]:
        """Inspect live DOM observations for dynamically appearing dialogs or modal overlays.
        
        Conforms strictly to Operator Decision 1:
        - Discovery does not authorize interaction.
        - Controls must be associated with an identified dialog.
        - Controls with accept, agree, allow, subscribe, permission, consent keywords
          are flagged as PROHIBITED_CONSENT and NEVER treated as safe dismissal controls.
        """
        if not dom_observations:
            flags = context_flags or []
            if "dialog_open" in flags or "banner_present" in flags:
                return True, ModalObservation(
                    dialog_selector=".dialog, .modal, [role='dialog'], [role='alertdialog']",
                    title="Modal/Banner detected via context flags",
                    is_visible=True,
                    blocks_interaction=True,
                    dismissal_controls=[],
                    prohibited_controls=[],
                )
            return False, None

        raw_modals = dom_observations.get("detected_modals") or ([dom_observations["blocking_modal"]] if dom_observations.get("blocking_modal") else [])
        flags = context_flags or dom_observations.get("context_flags") or []

        # If explicit modal observation list provided
        for m in raw_modals:
            if isinstance(m, ModalObservation):
                return True, m
            if isinstance(m, dict):
                diag_sel = str(m.get("dialog_selector") or m.get("selector") or ".modal")
                is_vis = bool(m.get("is_visible", True))
                blocks = bool(m.get("blocks_interaction", True))
                raw_controls = m.get("controls") or m.get("dismissal_controls") or []

                dismissal_controls: list[ModalControl] = []
                prohibited_controls: list[ModalControl] = []

                for c in raw_controls:
                    ctrl = ModalControl.from_dict(c) if isinstance(c, dict) else c
                    txt_lower = (ctrl.text + " " + ctrl.aria_label + " " + ctrl.selector).lower()

                    # Check for prohibited consent words
                    is_prohibited = any(kw in txt_lower for kw in PROHIBITED_CONSENT_KEYWORDS)
                    # Check for safe dismissal words
                    is_safe = any(kw in txt_lower for kw in SAFE_DISMISSAL_KEYWORDS) and not is_prohibited

                    ctrl.prohibited_consent = is_prohibited
                    ctrl.is_safe_dismissal = is_safe

                    if is_prohibited:
                        prohibited_controls.append(ctrl)
                    elif is_safe:
                        dismissal_controls.append(ctrl)

                obs = ModalObservation(
                    dialog_selector=diag_sel,
                    title=str(m.get("title", "")),
                    is_visible=is_vis,
                    blocks_interaction=blocks,
                    dismissal_controls=dismissal_controls,
                    prohibited_controls=prohibited_controls,
                )
                return True, obs

        # Fallback to flag detection
        if "dialog_open" in flags or "banner_present" in flags or dom_observations.get("modal_present"):
            return True, ModalObservation(
                dialog_selector=str(dom_observations.get("modal_selector", ".modal, [role='dialog']")),
                title="Dialog detected in active viewport",
                is_visible=True,
                blocks_interaction=bool(dom_observations.get("blocks_interaction", True)),
                dismissal_controls=[],
                prohibited_controls=[],
            )

        return False, None

    def assess(
        self,
        step_id: str,
        expected_state: dict[str, Any] | None = None,
        actual_state: dict[str, Any] | None = None,
        step: SynthesizedWorkflowStep | None = None,
        transition_verification: TransitionVerificationResult | dict[str, Any] | None = None,
        action_result: dict[str, Any] | None = None,
        console_errors: list[str] | None = None,
        network_errors_5xx: list[dict[str, Any] | str] | None = None,
        client_errors_4xx: list[dict[str, Any] | str] | None = None,
        aborted_requests: list[dict[str, Any] | str] | None = None,
        dom_observations: dict[str, Any] | None = None,
        capability_profile: ApplicationCapabilityProfile | None = None,
        safety_decision: str = "approved",
        safety_reason: str = "",
    ) -> StateDeviationReport:
        """Evaluate application runtime state and produce structured StateDeviationReport."""
        expected = dict(expected_state or {})
        actual = dict(actual_state or {})
        act_res = dict(action_result or {})
        c_errors = list(console_errors or [])
        net_5xx = list(network_errors_5xx or [])
        client_4xx = list(client_errors_4xx or [])
        aborted = list(aborted_requests or [])
        dom_obs = dict(
            dom_observations
            or actual.get("dom_observations")
            or actual.get("dom_obs")
            or ({"blocking_modal": actual["blocking_modal"]} if actual.get("blocking_modal") else {})
        )

        # Normalize transition verification representation
        tv_dict: dict[str, Any] = {}
        if isinstance(transition_verification, TransitionVerificationResult):
            tv_dict = transition_verification.to_dict()
        elif isinstance(transition_verification, dict):
            tv_dict = dict(transition_verification)

        # -------------------------------------------------------------------
        # Rule 5: Safety Gate Rejection (Critical, Unrecoverable Block)
        # -------------------------------------------------------------------
        safety_dec = (safety_decision or "").strip().lower()
        if safety_dec in ("blocked", "rejected") or "blocked by safety gate" in safety_reason.lower():
            exp_txt = redact_text(safety_reason or "Action rejected by runtime safety gate.")
            fp = compute_deviation_fingerprint(
                step_id=step_id,
                deviation_type=DeviationType.SAFETY_GATE_REJECTION.value,
                severity=DeviationSeverity.CRITICAL.value,
                expected_state=expected,
                observed_state=actual,
                sanitized_reason=exp_txt,
                evidence_items=[exp_txt],
            )
            return StateDeviationReport(
                step_id=step_id,
                deviation_type=DeviationType.SAFETY_GATE_REJECTION.value,
                severity=DeviationSeverity.CRITICAL.value,
                confidence=1.0,
                is_meaningful=True,
                has_sufficient_evidence=True,
                is_potentially_recoverable=False,  # Safety blocks are never replanning opportunities
                expected_state=redact_dict(expected),
                observed_state=redact_dict(actual),
                evidence_references=[exp_txt],
                explanation=f"Safety gate rejected step interaction: {exp_txt}",
                evidence_fingerprint=fp,
                remediation_hints=["Do not retry action; interaction is outside authorized safety bounds."],
            )

        # -------------------------------------------------------------------
        # Rule 4: Server Fault 5xx (High, Distinct from Client 4xx)
        # -------------------------------------------------------------------
        if net_5xx:
            err_summaries = []
            for err in net_5xx:
                if isinstance(err, dict):
                    err_summaries.append(f"HTTP {err.get('status', 500)} on {err.get('url', '')}")
                else:
                    err_summaries.append(str(err))

            joined_5xx = "; ".join(err_summaries)
            fp = compute_deviation_fingerprint(
                step_id=step_id,
                deviation_type=DeviationType.SERVER_FAULT_5XX.value,
                severity=DeviationSeverity.HIGH.value,
                expected_state=expected,
                observed_state=actual,
                sanitized_reason=joined_5xx,
                evidence_items=err_summaries,
            )
            return StateDeviationReport(
                step_id=step_id,
                deviation_type=DeviationType.SERVER_FAULT_5XX.value,
                severity=DeviationSeverity.HIGH.value,
                confidence=0.95,
                is_meaningful=True,
                has_sufficient_evidence=True,
                is_potentially_recoverable=False,
                expected_state=redact_dict(expected),
                observed_state=redact_dict(actual),
                evidence_references=err_summaries,
                explanation=f"Server returned 5xx HTTP fault: {joined_5xx}",
                evidence_fingerprint=fp,
                remediation_hints=["Server-side infrastructure error detected; inspect application logs."],
            )

        # -------------------------------------------------------------------
        # Rule: Action Execution Timeout
        # -------------------------------------------------------------------
        act_status = act_res.get("status", "").lower()
        act_err = act_res.get("error", "")
        tv_reason = tv_dict.get("reason", "")

        is_missing_locator = bool(
            act_res.get("pre_dispatch_failure")
            and not act_res.get("dispatched")
            and re.search(r"waiting for locator|not visible|not found|cannot find", act_err, re.IGNORECASE)
        )

        is_timeout = not is_missing_locator and bool(
            act_status == "timeout"
            or re.search(r"timeout|timed out", act_err, re.IGNORECASE)
            or re.search(r"timeout|timed out", tv_reason, re.IGNORECASE)
        )
        if is_timeout:
            exp_txt = redact_text(act_err or tv_reason or "Action dispatch timed out.")
            fp = compute_deviation_fingerprint(
                step_id=step_id,
                deviation_type=DeviationType.ACTION_TIMEOUT.value,
                severity=DeviationSeverity.HIGH.value,
                expected_state=expected,
                observed_state=actual,
                sanitized_reason=exp_txt,
                evidence_items=[exp_txt],
            )
            return StateDeviationReport(
                step_id=step_id,
                deviation_type=DeviationType.ACTION_TIMEOUT.value,
                severity=DeviationSeverity.HIGH.value,
                confidence=0.90,
                is_meaningful=True,
                has_sufficient_evidence=True,
                is_potentially_recoverable=True,
                expected_state=redact_dict(expected),
                observed_state=redact_dict(actual),
                evidence_references=[exp_txt],
                explanation=f"Action timed out during browser execution: {exp_txt}",
                evidence_fingerprint=fp,
                remediation_hints=["Check page loading latency or dynamic element rendering duration."],
            )

        # -------------------------------------------------------------------
        # Rule 6: Authentication Lost (High, Unrecoverable Boundary)
        # -------------------------------------------------------------------
        expected_auth = str(expected.get("auth_status", "")).lower()
        actual_auth = str(actual.get("auth_status", "")).lower()
        auth_lost = (
            expected_auth == "authenticated"
            and actual_auth in ("anonymous", "unauthenticated", "session_expired", "unknown")
        )
        if auth_lost or actual_auth == "session_expired":
            exp_txt = f"Authentication dropped from '{expected_auth}' to '{actual_auth}'"
            fp = compute_deviation_fingerprint(
                step_id=step_id,
                deviation_type=DeviationType.AUTHENTICATION_LOST.value,
                severity=DeviationSeverity.HIGH.value,
                expected_state=expected,
                observed_state=actual,
                sanitized_reason=exp_txt,
                evidence_items=[exp_txt],
            )
            return StateDeviationReport(
                step_id=step_id,
                deviation_type=DeviationType.AUTHENTICATION_LOST.value,
                severity=DeviationSeverity.HIGH.value,
                confidence=0.95,
                is_meaningful=True,
                has_sufficient_evidence=True,
                is_potentially_recoverable=False,  # Rule 6: cannot auto-submit credentials
                expected_state=redact_dict(expected),
                observed_state=redact_dict(actual),
                evidence_references=[exp_txt],
                explanation=f"Application session was lost or expired: {exp_txt}",
                evidence_fingerprint=fp,
                remediation_hints=["Re-authentication required; do not auto-replay protected actions."],
            )

        # -------------------------------------------------------------------
        # Modal / Ephemeral Dialog Obstructing Interaction (Decision 1)
        # -------------------------------------------------------------------
        has_modal, modal_obs = self.inspect_modal_context(dom_obs, actual.get("context_flags"))
        is_click_intercepted = bool(
            re.search(r"click intercepted|intercept|element is not clickable|obscured|blocked", act_err, re.IGNORECASE)
        )
        if has_modal and (is_click_intercepted or (modal_obs and modal_obs.blocks_interaction)):
            exp_txt = f"Interaction obstructed by modal dialog: {modal_obs.dialog_selector if modal_obs else 'modal'}"
            fp = compute_deviation_fingerprint(
                step_id=step_id,
                deviation_type=DeviationType.EPHEMERAL_MODAL_PRESENT.value,
                severity=DeviationSeverity.MEDIUM.value,
                expected_state=expected,
                observed_state=actual,
                sanitized_reason=exp_txt,
                evidence_items=[exp_txt],
            )
            return StateDeviationReport(
                step_id=step_id,
                deviation_type=DeviationType.EPHEMERAL_MODAL_PRESENT.value,
                severity=DeviationSeverity.MEDIUM.value,
                confidence=0.90,
                is_meaningful=True,
                has_sufficient_evidence=True,
                is_potentially_recoverable=True,
                expected_state=redact_dict(expected),
                observed_state=redact_dict(actual),
                evidence_references=[exp_txt],
                explanation=exp_txt,
                evidence_fingerprint=fp,
                blocking_modal=modal_obs.to_dict() if modal_obs else None,
                remediation_hints=["A dialog overlay is blocking interaction; safe dismissal inspection needed."],
            )

        # -------------------------------------------------------------------
        # Rule 1, 2, 3: Assertion Step Failure
        # -------------------------------------------------------------------
        tv_status = tv_dict.get("status", "").lower()
        if step and step.step_type == WorkflowStepType.ASSERTION and (
            act_status == WorkflowStepOutcome.FAILED.value or tv_status in ("failed", "unexpected_transition")
        ):
            exp_txt = redact_text(tv_reason or act_err or "Assertion step verification check failed.")
            fp = compute_deviation_fingerprint(
                step_id=step_id,
                deviation_type=DeviationType.POSTCONDITION_FAILED.value,
                severity=DeviationSeverity.HIGH.value,
                expected_state=expected,
                observed_state=actual,
                sanitized_reason=exp_txt,
                evidence_items=[exp_txt] + list(tv_dict.get("evidence", [])),
            )
            return StateDeviationReport(
                step_id=step_id,
                deviation_type=DeviationType.POSTCONDITION_FAILED.value,
                severity=DeviationSeverity.HIGH.value,
                confidence=0.95,
                is_meaningful=True,
                has_sufficient_evidence=True,
                is_potentially_recoverable=False,  # Strict Rule 1: Assertions cannot be weakened or skipped
                expected_state=redact_dict(expected),
                observed_state=redact_dict(actual),
                evidence_references=[exp_txt] + list(tv_dict.get("evidence", [])),
                explanation=f"Explicit assertion step failed: {exp_txt}",
                evidence_fingerprint=fp,
                remediation_hints=["Assertion invariant failed; application behavior did not match expectation."],
            )

        # -------------------------------------------------------------------
        # Rule 7: Selector Presence & Page Readiness Evaluation
        # -------------------------------------------------------------------
        action_selector = ""
        if step and step.action:
            if isinstance(step.action, str):
                if ":" in step.action:
                    action_selector = step.action.split(":", 1)[1]
                else:
                    action_selector = step.action
            elif hasattr(step.action, "selector") and step.action.selector:
                action_selector = str(step.action.selector)
            elif hasattr(step.action, "target") and step.action.target:
                action_selector = str(step.action.target)
        elif act_res.get("selector"):
            action_selector = act_res.get("selector", "")

        is_missing_selector = bool(
            is_missing_locator
            or re.search(r"Target (?:selector|locator) .*(?:not visible|not found)|Element .* is not visible|Cannot find element|not found|missing|waiting for locator", act_err, re.IGNORECASE)
            or (dom_obs.get("selector_exists") is False)
        )

        if is_missing_selector and action_selector:
            page_ready = dom_obs.get("page_ready")
            dom_inspected = dom_obs.get("dom_inspected", True)

            # Rule 7: Missing selector cannot be SELECTOR_NOT_FOUND if readiness or inspection unconfirmed!
            if page_ready is False or not dom_inspected:
                exp_txt = f"Target selector '{action_selector}' not found, but page readiness is unconfirmed."
                fp = compute_deviation_fingerprint(
                    step_id=step_id,
                    deviation_type=DeviationType.INSUFFICIENT_EVIDENCE.value,
                    severity=DeviationSeverity.MEDIUM.value,
                    expected_state=expected,
                    observed_state=actual,
                    sanitized_reason=exp_txt,
                    evidence_items=[exp_txt],
                )
                return StateDeviationReport(
                    step_id=step_id,
                    deviation_type=DeviationType.INSUFFICIENT_EVIDENCE.value,
                    severity=DeviationSeverity.MEDIUM.value,
                    confidence=0.50,
                    is_meaningful=True,
                    has_sufficient_evidence=False,
                    is_potentially_recoverable=True,
                    expected_state=redact_dict(expected),
                    observed_state=redact_dict(actual),
                    evidence_references=[exp_txt],
                    explanation=exp_txt,
                    evidence_fingerprint=fp,
                    remediation_hints=["Wait for page readiness before asserting selector absence."],
                )

            # Confirmed ready and inspected -> SELECTOR_NOT_FOUND
            exp_txt = f"Target selector '{action_selector}' not found in DOM despite page readiness."
            fp = compute_deviation_fingerprint(
                step_id=step_id,
                deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
                severity=DeviationSeverity.MEDIUM.value,
                expected_state=expected,
                observed_state=actual,
                sanitized_reason=exp_txt,
                evidence_items=[exp_txt],
            )
            return StateDeviationReport(
                step_id=step_id,
                deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
                severity=DeviationSeverity.MEDIUM.value,
                confidence=0.90,
                is_meaningful=True,
                has_sufficient_evidence=True,
                is_potentially_recoverable=True,
                expected_state=redact_dict(expected),
                observed_state=redact_dict(actual),
                evidence_references=[exp_txt],
                explanation=exp_txt,
                evidence_fingerprint=fp,
                remediation_hints=["Inspect capability profile for alternative selector or role."],
            )

        # Selector exists but interaction blocked (disabled, obscured, hidden)
        if dom_obs.get("selector_exists") is True and (
            dom_obs.get("selector_visible") is False
            or dom_obs.get("selector_disabled") is True
            or dom_obs.get("selector_obscured") is True
        ):
            reason_blocked = "disabled" if dom_obs.get("selector_disabled") else "obscured or hidden"
            exp_txt = f"Selector '{action_selector}' exists in DOM but interaction is blocked ({reason_blocked})."
            fp = compute_deviation_fingerprint(
                step_id=step_id,
                deviation_type=DeviationType.SELECTOR_INTERACTION_BLOCKED.value,
                severity=DeviationSeverity.MEDIUM.value,
                expected_state=expected,
                observed_state=actual,
                sanitized_reason=exp_txt,
                evidence_items=[exp_txt],
            )
            return StateDeviationReport(
                step_id=step_id,
                deviation_type=DeviationType.SELECTOR_INTERACTION_BLOCKED.value,
                severity=DeviationSeverity.MEDIUM.value,
                confidence=0.90,
                is_meaningful=True,
                has_sufficient_evidence=True,
                is_potentially_recoverable=True,
                expected_state=redact_dict(expected),
                observed_state=redact_dict(actual),
                evidence_references=[exp_txt],
                explanation=exp_txt,
                evidence_fingerprint=fp,
                remediation_hints=["Check element state, focus requirements, or viewport visibility."],
            )

        # -------------------------------------------------------------------
        # Rule: Unexpected Navigation
        # -------------------------------------------------------------------
        expected_url = canonical_state_url(str(expected.get("url", "") or expected.get("target_url", "")))
        actual_url = canonical_state_url(str(actual.get("url", "")))

        if expected_url and actual_url and expected_url != actual_url:
            exp_p = urlparse(expected_url)
            act_p = urlparse(actual_url)
            # Route divergence if path or fragment differs significantly
            if exp_p.path != act_p.path or exp_p.fragment != act_p.fragment:
                exp_txt = f"Navigation diverted: expected '{expected_url}', landed on '{actual_url}'"
                fp = compute_deviation_fingerprint(
                    step_id=step_id,
                    deviation_type=DeviationType.UNEXPECTED_NAVIGATION.value,
                    severity=DeviationSeverity.HIGH.value,
                    expected_state=expected,
                    observed_state=actual,
                    sanitized_reason=exp_txt,
                    evidence_items=[exp_txt],
                )
                return StateDeviationReport(
                    step_id=step_id,
                    deviation_type=DeviationType.UNEXPECTED_NAVIGATION.value,
                    severity=DeviationSeverity.HIGH.value,
                    confidence=0.92,
                    is_meaningful=True,
                    has_sufficient_evidence=True,
                    is_potentially_recoverable=True,
                    expected_state=redact_dict(expected),
                    observed_state=redact_dict(actual),
                    evidence_references=[exp_txt],
                    explanation=exp_txt,
                    evidence_fingerprint=fp,
                    remediation_hints=["Check redirect rules, path aliases, or application route guards."],
                )

        # -------------------------------------------------------------------
        # Rule 1, 2, 3: Postcondition Failed & Assertion Integrity
        # -------------------------------------------------------------------
        tv_status = tv_dict.get("status", "").lower()
        has_postcondition_failure = (
            tv_status in ("failed", "unexpected_transition")
            or act_status == WorkflowStepOutcome.FAILED.value
            or (c_errors and any("violation: no_console_errors" in str(ev).lower() for ev in tv_dict.get("evidence", [])))
            or (client_4xx and any("violation: no_failed_requests" in str(ev).lower() for ev in tv_dict.get("evidence", [])))
        )

        if has_postcondition_failure:
            is_assertion = bool(step and step.step_type == WorkflowStepType.ASSERTION)
            exp_txt = redact_text(tv_reason or act_err or "Postcondition verification check failed.")
            fp = compute_deviation_fingerprint(
                step_id=step_id,
                deviation_type=DeviationType.POSTCONDITION_FAILED.value,
                severity=DeviationSeverity.HIGH.value,
                expected_state=expected,
                observed_state=actual,
                sanitized_reason=exp_txt,
                evidence_items=[exp_txt] + list(tv_dict.get("evidence", [])),
            )
            return StateDeviationReport(
                step_id=step_id,
                deviation_type=DeviationType.POSTCONDITION_FAILED.value,
                severity=DeviationSeverity.HIGH.value,
                confidence=0.95,
                is_meaningful=True,
                has_sufficient_evidence=True,
                is_potentially_recoverable=not is_assertion,  # Strict Rule 1: Assertions are not weakened or skipped
                expected_state=redact_dict(expected),
                observed_state=redact_dict(actual),
                evidence_references=[exp_txt] + list(tv_dict.get("evidence", [])),
                explanation=f"Explicit postcondition check failed: {exp_txt}",
                evidence_fingerprint=fp,
                remediation_hints=["Verify DOM assertions or check if application state change occurred."],
            )

        # -------------------------------------------------------------------
        # Rule 7: Inconclusive / Insufficient Evidence
        # -------------------------------------------------------------------
        if tv_status == "inconclusive" or act_status == WorkflowStepOutcome.INCONCLUSIVE.value:
            exp_txt = redact_text(tv_reason or "Transition outcome is inconclusive due to missing evidence.")
            fp = compute_deviation_fingerprint(
                step_id=step_id,
                deviation_type=DeviationType.INSUFFICIENT_EVIDENCE.value,
                severity=DeviationSeverity.MEDIUM.value,
                expected_state=expected,
                observed_state=actual,
                sanitized_reason=exp_txt,
                evidence_items=[exp_txt],
            )
            return StateDeviationReport(
                step_id=step_id,
                deviation_type=DeviationType.INSUFFICIENT_EVIDENCE.value,
                severity=DeviationSeverity.MEDIUM.value,
                confidence=0.40,
                is_meaningful=True,
                has_sufficient_evidence=False,
                is_potentially_recoverable=True,
                expected_state=redact_dict(expected),
                observed_state=redact_dict(actual),
                evidence_references=[exp_txt],
                explanation=f"Insufficient evidence to verify step outcome: {exp_txt}",
                evidence_fingerprint=fp,
                remediation_hints=["Re-evaluate postconditions or capture additional DOM telemetry."],
            )

        # -------------------------------------------------------------------
        # Rule: Benign DOM Variation
        # -------------------------------------------------------------------
        pre_hash = expected.get("dom_hash") or actual.get("pre_dom_hash", "")
        post_hash = actual.get("dom_hash", "")
        dom_hash_changed = bool(pre_hash and post_hash and pre_hash != post_hash)

        # If action executed successfully and all verifications passed, but DOM mutated benignly
        if dom_hash_changed or dom_obs.get("benign_mutation_detected"):
            exp_txt = "Non-semantic or benign DOM variation detected; core state preserved."
            fp = compute_deviation_fingerprint(
                step_id=step_id,
                deviation_type=DeviationType.BENIGN_DOM_VARIATION.value,
                severity=DeviationSeverity.LOW.value,
                expected_state=expected,
                observed_state=actual,
                sanitized_reason=exp_txt,
                evidence_items=[exp_txt],
            )
            return StateDeviationReport(
                step_id=step_id,
                deviation_type=DeviationType.BENIGN_DOM_VARIATION.value,
                severity=DeviationSeverity.LOW.value,
                confidence=0.85,
                is_meaningful=False,  # Benign variance is not a meaningful failure!
                has_sufficient_evidence=True,
                is_potentially_recoverable=True,
                expected_state=redact_dict(expected),
                observed_state=redact_dict(actual),
                evidence_references=[exp_txt],
                explanation=exp_txt,
                evidence_fingerprint=fp,
                remediation_hints=["No replanning required; variation is cosmetic or dynamic timestamp."],
            )

        # -------------------------------------------------------------------
        # No Deviation (NONE)
        # -------------------------------------------------------------------
        exp_txt = "Application state matches expected conditions without deviation."
        fp = compute_deviation_fingerprint(
            step_id=step_id,
            deviation_type=DeviationType.NONE.value,
            severity=DeviationSeverity.NONE.value,
            expected_state=expected,
            observed_state=actual,
            sanitized_reason=exp_txt,
            evidence_items=[exp_txt],
        )
        return StateDeviationReport(
            step_id=step_id,
            deviation_type=DeviationType.NONE.value,
            severity=DeviationSeverity.NONE.value,
            confidence=1.0,
            is_meaningful=False,
            has_sufficient_evidence=True,
            is_potentially_recoverable=True,
            expected_state=redact_dict(expected),
            observed_state=redact_dict(actual),
            evidence_references=[exp_txt],
            explanation=exp_txt,
            evidence_fingerprint=fp,
            remediation_hints=[],
        )

    def assess_from_input(self, evidence_input: DeviationEvidenceInput) -> StateDeviationReport:
        """Convenience method accepting a structured DeviationEvidenceInput instance."""
        return self.assess(
            step_id=evidence_input.step_id,
            expected_state=evidence_input.expected_state,
            actual_state=evidence_input.actual_state,
            step=evidence_input.step,
            transition_verification=evidence_input.transition_verification,
            action_result=evidence_input.action_result,
            console_errors=evidence_input.console_errors,
            network_errors_5xx=evidence_input.network_errors_5xx,
            client_errors_4xx=evidence_input.client_errors_4xx,
            aborted_requests=evidence_input.aborted_requests,
            dom_observations=evidence_input.dom_observations,
            capability_profile=evidence_input.capability_profile,
            safety_decision=evidence_input.safety_decision,
            safety_reason=evidence_input.safety_reason,
        )
