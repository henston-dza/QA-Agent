"""Adaptive Workflow Planner (Phase 7.3.5.3).

Provides deterministic, evidence-based generation of revised workflow candidates
when RuntimeStateAssessment identifies a meaningful, potentially recoverable deviation.

Strict Planning Boundaries:
1. Pure Planning Component: Proposes candidate revisions; NEVER executes Playwright
   actions, navigates pages, retries steps, or dispatches browser commands.
2. Safety Gate Primacy: Every candidate must pass SynthesizedWorkflow.validate_dag(),
   WorkflowRuntimeSafetyGate checks, and origin/mutation restrictions.
3. Read-Only Invariance: Read-only workflows remain strictly read-only; allow_mutations
   cannot be elevated.
4. No Invented Evidence: Selectors and routes must be verified in the existing
   ApplicationCapabilityProfile or workflow evidence.
5. Modal Dismissal Caution: A label such as 'close' or 'cancel' is NOT proof of safety;
   ambiguous or consent-related controls are strictly rejected.
6. Deterministic Deduplication: Identical semantic inputs and evidence produce
   byte-for-byte identical candidate fingerprints; ping-pong cycles and duplicate
   candidates are suppressed.
7. Budget Boundary: Global budget limits (replanning cycles, retries, actions,
   alternative paths, modal dismissal proposals) are strictly enforced.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import urlparse

from qa_agent.core.models import (
    AdaptivePlanningBudget,
    ApplicationCapabilityProfile,
    CapabilityType,
    DeviationSeverity,
    DeviationType,
    FunctionalAction,
    ModalControl,
    ModalObservation,
    ReadOnlyAssurance,
    ReplanningStrategy,
    SideEffectClassification,
    StateDeviationReport,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowRevision,
    WorkflowStepOutcome,
    WorkflowStepType,
)
from qa_agent.logic.functional_planner import (
    DANGER_PATTERNS,
    is_dangerous_consequential_action,
)
from qa_agent.logic.safety import same_origin
from qa_agent.logic.workflow_execution_engine import WorkflowRuntimeSafetyGate


# Ambiguous keywords that disqualify a modal control from safe automated dismissal
AMBIGUOUS_MODAL_KEYWORDS: tuple[str, ...] = (
    "save",
    "submit",
    "apply",
    "update",
    "continue",
    "accept",
    "agree",
    "allow",
    "confirm",
    "delete",
    "destroy",
    "purge",
    "clear",
    "cancel subscription",
    "exit and delete",
    "save and exit",
    "yes",
    "ok",
)

CONSEQUENTIAL_TARGET_KEYWORDS: tuple[str, ...] = (
    "pay",
    "checkout",
    "buy",
    "purchase",
    "delete",
    "destroy",
    "purge",
    "transfer",
    "admin",
    "logout",
    "signout",
    "terminate",
)


def compute_candidate_fingerprint(
    workflow: SynthesizedWorkflow,
    strategy_applied: str,
) -> str:
    """Compute a mathematically deterministic SHA-256 fingerprint for a revised workflow candidate.
    
    Captures:
    - Ordered steps, step types, actions (action, selector, value), side effects, assurances,
      prerequisites, alternative steps.
    - Workflow objective, read-only status, risk level, relevant routes.
    - Strategy applied.
    Excludes timestamps, attempt counts, and random run identifiers.
    Preserves meaningful application selectors, routes, and IDs.
    """
    canonical_steps = []
    for sid in sorted(workflow.steps.keys()):
        s = workflow.steps[sid]
        act_dict = {}
        if s.action:
            act_dict = {
                "action": str(s.action.action),
                "selector": str(s.action.selector),
                "value": str(s.action.value),
            }
        canonical_steps.append({
            "step_id": s.step_id,
            "step_type": str(s.step_type if not hasattr(s.step_type, "value") else s.step_type.value),
            "action": act_dict,
            "side_effect": str(s.side_effect if not hasattr(s.side_effect, "value") else s.side_effect.value),
            "read_only_assurance": str(s.read_only_assurance if not hasattr(s.read_only_assurance, "value") else s.read_only_assurance.value),
            "prerequisites": sorted(s.prerequisites),
            "alternative_step_ids": sorted(s.alternative_step_ids),
        })

    canonical_payload = {
        "workflow_id": workflow.workflow_id,
        "objective": workflow.objective,
        "read_only": workflow.read_only,
        "risk_level": workflow.risk_level,
        "strategy_applied": strategy_applied,
        "steps": canonical_steps,
    }

    canonical_str = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()


class AdaptiveWorkflowPlanner:
    """Deterministic, evidence-based adaptive workflow replanning synthesizer."""

    def __init__(
        self,
        base_url: str = "",
        allow_mutations: bool = False,
        min_confidence_threshold: float = 0.70,
    ) -> None:
        self.base_url = base_url
        self.allow_mutations = allow_mutations
        self.min_confidence_threshold = min_confidence_threshold
        self.safety_gate = WorkflowRuntimeSafetyGate(base_url=base_url, allow_mutations=allow_mutations)

    def propose_revision(
        self,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None = None,
        execution_evidence: list[dict[str, Any]] | None = None,
        budget: AdaptivePlanningBudget | None = None,
        previously_evaluated_fingerprints: set[str] | None = None,
        revision_history: list[WorkflowRevision] | None = None,
    ) -> WorkflowRevision:
        """Evaluate a reported state deviation and generate a validated candidate WorkflowRevision."""
        prev_fps = previously_evaluated_fingerprints or set()
        history = revision_history or []
        bgt = budget or AdaptivePlanningBudget()

        parent_rev_id = history[-1].revision_id if history else None
        rev_num = len(history) + 1

        # -------------------------------------------------------------------
        # 1. Budget Boundary Check
        # -------------------------------------------------------------------
        can_replan, budget_reason = bgt.can_replan()
        if not can_replan:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_budget_exhausted",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale="Replanning aborted: global budget limits reached.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                revised_workflow=None,
                validation_status="rejected",
                rejection_reasons=["Replanning cycle limit reached: " + budget_reason, budget_reason],
            )

        bgt.consume_cycle()

        # -------------------------------------------------------------------
        # 2. Fail-Closed Evidence & Recoverability Checks
        # -------------------------------------------------------------------
        dev_type = deviation_report.deviation_type
        failed_step = original_workflow.steps.get(deviation_report.step_id)

        # Rule 3: Assertions cannot be skipped, deleted, or substituted with non-assertions
        if failed_step and failed_step.step_type == WorkflowStepType.ASSERTION.value:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_assertion_invariant",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale="Assertion step invariant failed; mandatory assertions cannot be weakened, skipped, or removed.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                revised_workflow=None,
                validation_status="rejected",
                rejection_reasons=["Mandatory assertion steps cannot be removed or replaced."],
            )

        # Unrecoverable boundaries: Safety gate rejection and Authentication loss
        if dev_type == DeviationType.SAFETY_GATE_REJECTION.value:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_safety_blocked",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale="Safety gate rejection is a permanent policy block; alternative action generation is prohibited.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                revised_workflow=None,
                validation_status="rejected",
                rejection_reasons=["Action was blocked by runtime safety gate; replanning past safety blocks is prohibited."],
            )

        if dev_type == DeviationType.AUTHENTICATION_LOST.value:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_auth_lost",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale="Authentication loss is an unrecoverable boundary; automatic credential re-submission is prohibited.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                revised_workflow=None,
                validation_status="rejected",
                rejection_reasons=["Session expired or authentication dropped; operator re-authentication required."],
            )

        # Insufficient evidence check
        if not deviation_report.has_sufficient_evidence:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_insufficient_evidence",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale="Deviation report lacks sufficient observable evidence to formulate safe remediation.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                revised_workflow=None,
                validation_status="rejected",
                rejection_reasons=[
                    "INSUFFICIENT_EVIDENCE cannot generate dynamic settling without confirmed execution evidence.",
                    "Insufficient evidence in deviation report to formulate safe remediation.",
                ],
            )

        # Benign DOM variation does not warrant replanning
        if dev_type == DeviationType.BENIGN_DOM_VARIATION.value or not deviation_report.is_meaningful:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_benign_no_replan",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale="Observed variation is cosmetic or benign; no workflow modification warranted.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                revised_workflow=None,
                validation_status="rejected",
                rejection_reasons=["Benign DOM variation does not warrant workflow replanning."],
            )

        # Confidence threshold check
        if deviation_report.confidence < self.min_confidence_threshold:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_low_confidence",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale=f"Reported confidence ({deviation_report.confidence:.2f}) is below minimum threshold ({self.min_confidence_threshold:.2f}).",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                revised_workflow=None,
                validation_status="rejected",
                rejection_reasons=[f"Deviation confidence {deviation_report.confidence:.2f} below threshold {self.min_confidence_threshold:.2f}."],
            )

        # Finding 2: Blocked selectors (disabled, hidden, application restrictions) cannot be bypassed
        if dev_type == DeviationType.SELECTOR_INTERACTION_BLOCKED.value:
            expl = deviation_report.explanation.lower()
            obs_str = str(deviation_report.observed_state).lower()
            if "disabled" in expl or "disabled" in obs_str:
                return WorkflowRevision(
                    revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_disabled_blocked",
                    workflow_id=original_workflow.workflow_id,
                    parent_revision_id=parent_rev_id,
                    revision_number=rev_num,
                    strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                    rationale="Disabled UI elements cannot be bypassed via selector substitution.",
                    evidence_fingerprint=deviation_report.evidence_fingerprint,
                    revised_workflow=None,
                    validation_status="rejected",
                    rejection_reasons=["Disabled UI elements cannot be bypassed via selector substitution."],
                )
            if "hidden" in expl or "obscured" in expl or "not visible" in expl or "hidden" in obs_str or "visible': false" in obs_str:
                return WorkflowRevision(
                    revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_hidden_blocked",
                    workflow_id=original_workflow.workflow_id,
                    parent_revision_id=parent_rev_id,
                    revision_number=rev_num,
                    strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                    rationale="Hidden or obscured UI elements cannot be bypassed via selector substitution.",
                    evidence_fingerprint=deviation_report.evidence_fingerprint,
                    revised_workflow=None,
                    validation_status="rejected",
                    rejection_reasons=["Hidden or obscured UI elements cannot be bypassed via selector substitution."],
                )
            # Stale/detached exception requires explicit evidence of detachment
            is_stale = "stale" in expl or "detached" in expl or "stale" in obs_str
            if not is_stale:
                return WorkflowRevision(
                    revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_restriction_blocked",
                    workflow_id=original_workflow.workflow_id,
                    parent_revision_id=parent_rev_id,
                    revision_number=rev_num,
                    strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                    rationale="Application-imposed interaction restrictions cannot be bypassed via selector substitution.",
                    evidence_fingerprint=deviation_report.evidence_fingerprint,
                    revised_workflow=None,
                    validation_status="rejected",
                    rejection_reasons=["Application-imposed interaction restrictions and blocked selectors cannot be bypassed via selector substitution."],
                )

        if not deviation_report.is_potentially_recoverable:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_unrecoverable",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale="Deviation is flagged as unrecoverable by state assessment.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                revised_workflow=None,
                validation_status="rejected",
                rejection_reasons=["Deviation marked unrecoverable in state assessment report."],
            )

        # -------------------------------------------------------------------
        # 3. Strategy Dispatch
        # -------------------------------------------------------------------
        candidate: WorkflowRevision | None = None

        if dev_type == DeviationType.SELECTOR_INTERACTION_BLOCKED.value:
            # If stale element detachment evidence was verified above, continue to substitution
            candidate = self._propose_selector_substitution(
                original_workflow, deviation_report, capability_profile, bgt, parent_rev_id, rev_num
            )

        elif dev_type == DeviationType.SELECTOR_NOT_FOUND.value:
            # Requires confirmed page readiness and sufficient evidence
            if deviation_report.observed_state.get("page_ready") is False or not deviation_report.has_sufficient_evidence:
                return WorkflowRevision(
                    revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_readiness_unconfirmed",
                    workflow_id=original_workflow.workflow_id,
                    parent_revision_id=parent_rev_id,
                    revision_number=rev_num,
                    strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                    rationale="Selector substitution requires confirmed page readiness and complete DOM inspection.",
                    evidence_fingerprint=deviation_report.evidence_fingerprint,
                    revised_workflow=None,
                    validation_status="rejected",
                    rejection_reasons=["Missing selector cannot be substituted without confirmed page readiness."],
                )
            candidate = self._propose_selector_substitution(
                original_workflow, deviation_report, capability_profile, bgt, parent_rev_id, rev_num
            )

        elif dev_type == DeviationType.EPHEMERAL_MODAL_PRESENT.value:
            candidate = self._propose_modal_dismissal(
                original_workflow, deviation_report, bgt, parent_rev_id, rev_num
            )

        elif dev_type in (DeviationType.UNEXPECTED_NAVIGATION.value, DeviationType.POSTCONDITION_FAILED.value):
            failed_step = original_workflow.steps.get(deviation_report.step_id)
            if failed_step and failed_step.step_type == WorkflowStepType.NAVIGATION.value:
                candidate = self._propose_alternative_navigation(
                    original_workflow, deviation_report, capability_profile, bgt, parent_rev_id, rev_num
                )
            elif dev_type == DeviationType.POSTCONDITION_FAILED.value and failed_step and failed_step.step_type == WorkflowStepType.ASSERTION.value:
                # Rule 3: Assertions cannot be skipped, deleted, or substituted with non-assertions
                return WorkflowRevision(
                    revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_assertion_invariant",
                    workflow_id=original_workflow.workflow_id,
                    parent_revision_id=parent_rev_id,
                    revision_number=rev_num,
                    strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                    rationale="Assertion step invariant failed; mandatory assertions cannot be weakened, skipped, or removed.",
                    evidence_fingerprint=deviation_report.evidence_fingerprint,
                    revised_workflow=None,
                    validation_status="rejected",
                    rejection_reasons=["Mandatory assertion steps cannot be removed or replaced."],
                )

        elif dev_type in (DeviationType.INSUFFICIENT_EVIDENCE.value, DeviationType.ACTION_TIMEOUT.value):
            # Finding 1: Dynamic settling correction
            # Settling candidate may only be generated when:
            # 1. Sufficient evidence of execution state exists
            # 2. Original action dispatch is confirmed
            # 3. Transition verifier reports explicitly inconclusive outcome
            # 4. Reasonably passive observation condition
            # 5. Original action not repeated
            if not deviation_report.has_sufficient_evidence:
                return WorkflowRevision(
                    revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_insufficient_evidence",
                    workflow_id=original_workflow.workflow_id,
                    parent_revision_id=parent_rev_id,
                    revision_number=rev_num,
                    strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                    rationale="INSUFFICIENT_EVIDENCE caused by missing readiness, incomplete inspection or ambiguous status produces no candidate.",
                    evidence_fingerprint=deviation_report.evidence_fingerprint,
                    revised_workflow=None,
                    validation_status="rejected",
                    rejection_reasons=["INSUFFICIENT_EVIDENCE cannot generate dynamic settling without confirmed execution evidence."],
                )
            candidate = self._propose_dynamic_settling(
                original_workflow, deviation_report, execution_evidence, bgt, parent_rev_id, rev_num
            )

        # If no specific strategy matched or candidate not generated
        if candidate is None:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_no_candidate",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale=f"No applicable deterministic replanning strategy for deviation '{dev_type}'.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                revised_workflow=None,
                validation_status="rejected",
                rejection_reasons=[f"No applicable replanning strategy for deviation type '{dev_type}'."],
            )

        # -------------------------------------------------------------------
        # 4. Strict Safety Validation & Deduplication Checks
        # -------------------------------------------------------------------
        if candidate.revised_workflow is not None:
            # 4a. Candidate Fingerprint
            c_fp = compute_candidate_fingerprint(candidate.revised_workflow, candidate.strategy_applied)
            candidate.candidate_fingerprint = c_fp

            # 4b. Previously Evaluated Candidate Suppression
            if c_fp in prev_fps:
                candidate.validation_status = "rejected"
                candidate.rejection_reasons.append("Duplicate candidate: Previously evaluated candidate suppressed (exact workflow revision has already been evaluated).")
                candidate.revised_workflow = None
                return candidate

            # 4c. Ping-Pong Cycle Detection
            for prev_rev in history:
                if prev_rev.candidate_fingerprint == c_fp:
                    candidate.validation_status = "rejected"
                    candidate.rejection_reasons.append("Ping-pong cycle detected: candidate matches previous revision in lineage.")
                    candidate.revised_workflow = None
                    return candidate

            # 4d. Strict Multi-Factor Safety & Invariant Validation
            is_valid, validation_errors = self._validate_candidate_revision(candidate, original_workflow)
            if not is_valid:
                candidate.validation_status = "rejected"
                candidate.rejection_reasons.extend(validation_errors)
                candidate.revised_workflow = None
                return candidate

        return candidate

    # =======================================================================
    # Strategy A: Selector Substitution
    # =======================================================================
    def _propose_selector_substitution(
        self,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        budget: AdaptivePlanningBudget,
        parent_rev_id: str | None,
        rev_num: int,
    ) -> WorkflowRevision:
        """Find verified equivalent selector from ApplicationCapabilityProfile without inventing selectors."""
        failed_sid = deviation_report.step_id
        failed_step = original_workflow.steps.get(failed_sid)
        if not failed_step or not failed_step.action:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_missing_step",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
                rationale="Failed step or action missing from original workflow.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=[f"Step '{failed_sid}' does not exist or lacks action in original workflow."],
            )

        # Check step retry budget
        can_retry, retry_msg = budget.can_retry_step(failed_sid)
        if not can_retry:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_retry_exhausted",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
                rationale="Step retry limit reached.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=[retry_msg],
            )

        failed_sel = failed_step.action.selector or ""

        # Search capability profile for verified alternative
        candidate_selectors: list[str] = []
        if capability_profile:
            # 1. Search capability evidence sources and attributes
            for cap_name, cap in capability_profile.capabilities.items():
                attrs = cap.attributes or {}
                # Check for explicit selectors list
                for sel in (attrs.get("selectors") or attrs.get("inputs") or attrs.get("controls") or attrs.get("samples") or []):
                    if isinstance(sel, str) and sel and sel != failed_sel:
                        candidate_selectors.append(sel)
                # Check evidence sources
                for ev in cap.evidence_sources:
                    # Look for selector-like patterns
                    matches = re.findall(r"(?:[#\.][a-zA-Z0-9_-]+|input\[[^\]]+\]|button\[[^\]]+\]|form\s+[a-zA-Z0-9_\-\.\#]+)", ev)
                    for m in matches:
                        if m and m != failed_sel:
                            candidate_selectors.append(m)

        # Deterministically deduplicate candidate selectors preserving order
        unique_selectors = []
        seen = {failed_sel}
        for sel in candidate_selectors:
            if sel not in seen:
                seen.add(sel)
                unique_selectors.append(sel)

        if not unique_selectors:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_no_replacement",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
                rationale="No verified alternative selector found in ApplicationCapabilityProfile.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=["No verified alternative selector found in ApplicationCapabilityProfile."],
            )

        # Choose the first verified candidate that passes safety check
        chosen_sel = None
        rejection_notes = []
        for sel in unique_selectors:
            # Semantic role and consequential check
            sel_lower = sel.lower()
            if any(kw in sel_lower for kw in CONSEQUENTIAL_TARGET_KEYWORDS):
                rejection_notes.append(f"Candidate selector '{sel}' rejected: contains consequential keyword.")
                continue
            if is_dangerous_consequential_action(FunctionalAction(action=failed_step.action.action, selector=sel)):
                rejection_notes.append(f"Candidate selector '{sel}' rejected: dangerous consequential operation.")
                continue
            chosen_sel = sel
            break

        if not chosen_sel:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_consequential_rejected",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
                rationale="All discovered alternative selectors were rejected due to consequential or dangerous targets.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=rejection_notes or ["Candidate selectors targeted prohibited operations."],
            )

        # Build revised workflow
        revised_wf = SynthesizedWorkflow.from_dict(original_workflow.to_dict())
        revised_step = revised_wf.steps[failed_sid]
        orig_act = revised_step.action
        revised_step.action = FunctionalAction(
            action=orig_act.action if orig_act else "click",
            selector=chosen_sel,
            by="css",
            value=orig_act.value if orig_act else "",
            expected=orig_act.expected if orig_act else "",
            timeout_ms=orig_act.timeout_ms if orig_act else 5000,
            optional=orig_act.optional if orig_act else False,
            description=f"Substituted selector '{chosen_sel}' for failed '{failed_sel}'",
        )
        revised_step.target = chosen_sel
        # Preserve original contracts: prerequisites, preconditions, postconditions, auth, assurances
        revised_step.prerequisites = list(failed_step.prerequisites)
        revised_step.preconditions = list(failed_step.preconditions)
        revised_step.expected_postconditions = list(failed_step.expected_postconditions)
        revised_step.step_type = failed_step.step_type
        revised_step.side_effect = failed_step.side_effect
        revised_step.read_only_assurance = failed_step.read_only_assurance
        revised_step.requires_auth = failed_step.requires_auth
        revised_step.requires_state_transition = failed_step.requires_state_transition
        revised_step.alternative_step_ids = list(failed_step.alternative_step_ids)
        revised_wf.reconcile_semantics()

        budget.record_step_retry(failed_sid)

        return WorkflowRevision(
            revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_sel_sub",
            workflow_id=original_workflow.workflow_id,
            parent_revision_id=parent_rev_id,
            revision_number=rev_num,
            modified_step_ids=[failed_sid],
            strategy_applied=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
            rationale=f"Substituted failed selector '{failed_sel}' with verified equivalent '{chosen_sel}' from discovered capabilities.",
            supporting_evidence=[f"Discovered in capability profile: '{chosen_sel}'"],
            evidence_fingerprint=deviation_report.evidence_fingerprint,
            revised_workflow=revised_wf,
            validation_status="valid",
        )

    # =======================================================================
    # Strategy B: Ephemeral Obstruction Mitigation (Decision 1)
    # =======================================================================
    def _propose_modal_dismissal(
        self,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        budget: AdaptivePlanningBudget,
        parent_rev_id: str | None,
        rev_num: int,
    ) -> WorkflowRevision:
        """Generate safe modal dismissal pre-step without executing interaction."""
        failed_sid = deviation_report.step_id
        failed_step = original_workflow.steps.get(failed_sid)
        if not failed_step:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_modal_no_step",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.EPHEMERAL_OBSTRUCTION_MITIGATION.value,
                rationale="Failed step missing from workflow.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=[f"Step '{failed_sid}' does not exist in workflow."],
            )

        can_modal, modal_msg = budget.can_propose_modal_dismissal()
        if not can_modal:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_modal_budget_exhausted",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.EPHEMERAL_OBSTRUCTION_MITIGATION.value,
                rationale="Modal dismissal proposal limit reached.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=[modal_msg],
            )

        modal_data = deviation_report.blocking_modal
        if not modal_data:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_modal_data_missing",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.EPHEMERAL_OBSTRUCTION_MITIGATION.value,
                rationale="Blocking modal diagnostics missing from deviation report.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=["Blocking modal diagnostics missing from deviation report."],
            )

        # Inspect dismissal controls (Finding 3: Label is NOT proof of safety!)
        raw_controls = modal_data.get("dismissal_controls") or []
        dialog_sel = str(modal_data.get("dialog_selector") or "").strip()
        safe_control: ModalControl | None = None
        rejection_reasons = []

        for c_dict in raw_controls:
            ctrl = ModalControl.from_dict(c_dict) if isinstance(c_dict, dict) else c_dict
            txt_lower = (ctrl.text + " " + ctrl.aria_label + " " + ctrl.selector).lower()
            ctrl_sel = ctrl.selector.strip()

            # 1. Dialog scoping requirement: must belong to the identified dialog
            is_scoped = False
            if dialog_sel:
                if ctrl_sel.startswith(dialog_sel) or dialog_sel in ctrl_sel:
                    is_scoped = True
                elif any(k in ctrl_sel for k in (".modal", ".dialog", "modal-", "dialog-", "modal__")):
                    is_scoped = True
            elif any(p in ctrl_sel for p in (".modal", ".dialog", "[role='dialog']", "[role=\"dialog\"]", ".popup", ".banner")):
                is_scoped = True

            if not is_scoped:
                rejection_reasons.append(f"Control '{ctrl.selector}' rejected: control does not belong to identified dialog '{dialog_sel}'.")
                continue

            # 2. Prohibited consent check
            if ctrl.prohibited_consent or any(kw in txt_lower for kw in ("agree", "accept", "allow", "subscribe", "consent", "opt-in", "permission")):
                rejection_reasons.append(f"Control '{ctrl.selector}' rejected: consent/agreement action prohibited.")
                continue

            # 3. Explicit close affordance (close, dismiss, x, aria-label="close")
            # Ambiguous "cancel", "exit" without close affordance must be rejected
            is_explicit_close = bool(
                re.search(r"\bclose\b|\bdismiss\b|\b[xX]\b", txt_lower)
                or "aria-label=\"close\"" in txt_lower
                or "aria-label='close'" in txt_lower
                or "data-dismiss" in txt_lower
                or "modal-close" in txt_lower
                or "dialog-close" in txt_lower
            )
            if not is_explicit_close:
                rejection_reasons.append(f"Control '{ctrl.selector}' rejected: lacks explicit close affordance (ambiguous cancel/exit).")
                continue

            # 4. Ambiguity check on control label and aria-label
            ctrl_label = (ctrl.text + " " + ctrl.aria_label).lower()
            if any(re.search(r"\b" + re.escape(kw) + r"\b", ctrl_label) for kw in AMBIGUOUS_MODAL_KEYWORDS):
                rejection_reasons.append(f"Control '{ctrl.selector}' rejected: ambiguous or consequential text '{ctrl.text}'.")
                continue

            # 5. Consequential selector / Destructive navigation check
            if any(kw in txt_lower for kw in CONSEQUENTIAL_TARGET_KEYWORDS) or any(kw in ctrl_sel.lower() for kw in ("/logout", "/delete", "/account", "/signout", "/login")):
                rejection_reasons.append(f"Control '{ctrl.selector}' rejected: contains destructive or authentication route.")
                continue

            # 6. Form submission check
            if "submit" in ctrl_sel.lower() or ctrl.role == "submit":
                rejection_reasons.append(f"Control '{ctrl.selector}' rejected: form submission control.")
                continue

            # 7. Scope verification: selector must be scoped or explicit
            if ctrl_sel in ("button", "a", "div", "span"):
                rejection_reasons.append(f"Control '{ctrl.selector}' rejected: overly broad unscoped selector.")
                continue

            safe_control = ctrl
            break

        if not safe_control:
            all_reasons = ["No unambiguous, safe dismissal control found for blocking modal."] + rejection_reasons
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_no_safe_dismissal",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.EPHEMERAL_OBSTRUCTION_MITIGATION.value,
                rationale="No unambiguous, safe dismissal control found for blocking modal.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=all_reasons,
            )

        # Build revised workflow with prepended dismissal step
        revised_wf = SynthesizedWorkflow.from_dict(original_workflow.to_dict())
        dismiss_sid = f"dismiss_obstruction_for_{failed_sid}"

        dismiss_step = SynthesizedWorkflowStep(
            step_id=dismiss_sid,
            name=f"Dismiss Blocking Modal for {failed_step.name}",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(
                action="click",
                selector=safe_control.selector,
                optional=True,
                timeout_ms=2500,
                description=f"Safely dismiss blocking dialog using '{safe_control.selector}'",
            ),
            prerequisites=list(failed_step.prerequisites),
            side_effect=SideEffectClassification.EPHEMERAL_UI.value,
            read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
            requires_state_transition=False,
            description="Ephemeral modal dismissal step.",
        )

        revised_wf.steps[dismiss_sid] = dismiss_step

        # Update failed_step prerequisites to wait for modal dismissal
        revised_failed_step = revised_wf.steps[failed_sid]
        revised_failed_step.prerequisites = [dismiss_sid]

        revised_wf.validate_dag()
        revised_wf.reconcile_semantics()

        budget.record_modal_dismissal_proposal()

        return WorkflowRevision(
            revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_modal_dismiss",
            workflow_id=original_workflow.workflow_id,
            parent_revision_id=parent_rev_id,
            revision_number=rev_num,
            modified_step_ids=[failed_sid],
            inserted_step_ids=[dismiss_sid],
            strategy_applied=ReplanningStrategy.EPHEMERAL_OBSTRUCTION_MITIGATION.value,
            rationale=f"Prepend safe dismissal step using vetted control '{safe_control.selector}' to clear blocking dialog.",
            supporting_evidence=[f"Vetted safe dismissal control: '{safe_control.selector}' (role: {safe_control.role})"],
            evidence_fingerprint=deviation_report.evidence_fingerprint,
            revised_workflow=revised_wf,
            validation_status="valid",
        )

    # =======================================================================
    # Strategy C: Alternative Navigation Path
    # =======================================================================
    def _propose_alternative_navigation(
        self,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        budget: AdaptivePlanningBudget,
        parent_rev_id: str | None,
        rev_num: int,
    ) -> WorkflowRevision:
        """Find verified same-origin alternative route from discovered capabilities."""
        failed_sid = deviation_report.step_id
        failed_step = original_workflow.steps.get(failed_sid)
        if not failed_step or not failed_step.action:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_nav_no_step",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.ALTERNATIVE_NAVIGATION_PATH.value,
                rationale="Failed navigation step missing from workflow.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=[f"Step '{failed_sid}' does not exist in workflow."],
            )

        can_alt, alt_msg = budget.can_attempt_alternative(failed_sid)
        if not can_alt:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_nav_budget_exhausted",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.ALTERNATIVE_NAVIGATION_PATH.value,
                rationale="Alternative navigation attempt limit reached.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=[alt_msg],
            )

        failed_dest = failed_step.action.selector or failed_step.action.value or failed_step.target
        candidate_routes: list[str] = []

        if capability_profile:
            for route in capability_profile.discovered_routes:
                if route and route != failed_dest:
                    candidate_routes.append(route)
            # Check navigation menu samples
            nav_cap = capability_profile.capabilities.get(CapabilityType.NAVIGATION_MENU.value)
            if nav_cap:
                for smp in (nav_cap.attributes.get("samples") or []):
                    if isinstance(smp, str) and smp != failed_dest:
                        candidate_routes.append(smp)

        # Filter same-origin, non-cloud, non-destructive, and semantically relevant routes
        valid_route = None
        base = self.base_url or original_workflow.app_identity or "http://localhost/"
        rejection_reasons = []

        f_path = urlparse(failed_dest).path.rstrip("/")
        f_parts = [p for p in f_path.split("/") if p]
        f_section = f_parts[0] if f_parts else ""

        UNRELATED_STATIC_OR_AUTH = (
            "/login", "/signin", "/signup", "/register", "/auth",
            "/faq", "/terms", "/privacy", "/contact", "/support",
            "/help", "/legal", "/status", "/about", "/tos", "/careers", "/blog"
        )

        for r in candidate_routes:
            if "169.254." in r or "metadata" in r:
                rejection_reasons.append(f"Route '{r}' rejected: cloud metadata.")
                continue
            if not r.startswith(("/", "#")):
                if not same_origin(r, base):
                    rejection_reasons.append(f"Route '{r}' rejected: external origin.")
                    continue
            if any(kw in r.lower() for kw in ("/logout", "/delete", "/destroy", "/signout", "/admin/")):
                rejection_reasons.append(f"Route '{r}' rejected: destructive destination.")
                continue

            r_path = urlparse(r).path.rstrip("/")
            r_parts = [p for p in r_path.split("/") if p]
            r_section = r_parts[0] if r_parts else ""

            # Authentication preservation check: route must preserve authentication boundary
            if not failed_step.requires_auth:
                if any(kw in r.lower() for kw in ("/account", "/admin", "/settings", "/dashboard", "/orders", "/profile")):
                    rejection_reasons.append(f"Route '{r}' rejected: attempts to access authenticated destination without authentication.")
                    continue
            else:
                # If original step required auth, alternative must not be a public-only bypass
                if r_path in ("/", "/home", "/public"):
                    rejection_reasons.append(f"Route '{r}' rejected: bypasses required authentication context.")
                    continue

            # Reject static/FAQ/auth routes when navigating for functional or e-commerce actions
            if any(r_path == u or r_path.startswith(f"{u}/") for u in UNRELATED_STATIC_OR_AUTH):
                rejection_reasons.append(f"Route '{r}' rejected: static, informational, or auth route cannot replace functional navigation.")
                continue

            # Semantic relevance check: must share base section or route prefix, OR functional catalog/search domain
            is_relevant = False
            if f_section and r_section and f_section == r_section:
                is_relevant = True
            elif f_path and (r_path.startswith(f_path) or f_path.startswith(r_path)):
                is_relevant = True
            elif f_path in ("/", "/home", "/index", ""):
                # Root navigation can reroute to functional catalog / browse entrypoints
                if any(kw in r_path.lower() for kw in ("catalog", "browse", "shop", "items", "products", "search")):
                    is_relevant = True

            if not is_relevant:
                rejection_reasons.append(f"Route '{r}' rejected: semantically unrelated to original destination '{failed_dest}'.")
                continue

            valid_route = r
            break

        if not valid_route:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_no_alt_route",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.ALTERNATIVE_NAVIGATION_PATH.value,
                rationale="No verified alternative same-origin route discovered in ApplicationCapabilityProfile.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=rejection_reasons or ["No verified alternative same-origin route discovered."],
            )

        # Build revised workflow
        revised_wf = SynthesizedWorkflow.from_dict(original_workflow.to_dict())
        rev_step = revised_wf.steps[failed_sid]
        orig_act = rev_step.action
        rev_step.action = FunctionalAction(
            action="navigate",
            selector=valid_route,
            value=valid_route,
            timeout_ms=orig_act.timeout_ms if orig_act else 5000,
            description=f"Reroute navigation to verified route '{valid_route}'",
        )
        rev_step.target = valid_route
        revised_wf.reconcile_semantics()

        budget.record_alternative_attempt(failed_sid)

        return WorkflowRevision(
            revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_reroute",
            workflow_id=original_workflow.workflow_id,
            parent_revision_id=parent_rev_id,
            revision_number=rev_num,
            modified_step_ids=[failed_sid],
            strategy_applied=ReplanningStrategy.ALTERNATIVE_NAVIGATION_PATH.value,
            rationale=f"Rerouted failed navigation from '{failed_dest}' to verified alternative route '{valid_route}'.",
            supporting_evidence=[f"Verified route in capability profile: '{valid_route}'"],
            evidence_fingerprint=deviation_report.evidence_fingerprint,
            revised_workflow=revised_wf,
            validation_status="valid",
        )

    # =======================================================================
    # Strategy D: Dynamic Settling
    # =======================================================================
    def _propose_dynamic_settling(
        self,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        execution_evidence: list[WorkflowStepExecutionRecord] | None,
        budget: AdaptivePlanningBudget,
        parent_rev_id: str | None,
        rev_num: int,
    ) -> WorkflowRevision:
        """Generate bounded passive observation wait step; never re-execute the original action."""
        failed_sid = deviation_report.step_id
        failed_step = original_workflow.steps.get(failed_sid)
        if not failed_step:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_settle_no_step",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale="Failed step missing from workflow.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=[f"Step '{failed_sid}' does not exist in workflow."],
            )

        # 1. Evidence sufficiency check
        if not deviation_report.has_sufficient_evidence:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_settle_insufficient_evidence",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale="Insufficient evidence of execution state does not permit settling.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=["INSUFFICIENT_EVIDENCE caused by missing readiness, incomplete DOM inspection or ambiguous execution status produces no candidate."],
            )

        # 2. Action dispatch confirmation check
        dispatch_confirmed = False
        timeout_before_dispatch = False
        expl = deviation_report.explanation.lower()
        obs = deviation_report.observed_state or {}

        if obs.get("action_dispatched") is True or obs.get("dispatch_confirmed") is True or obs.get("action_status") == "dispatched":
            dispatch_confirmed = True
        if obs.get("action_dispatched") is False or obs.get("dispatch_confirmed") is False:
            dispatch_confirmed = False

        if execution_evidence:
            for rec in execution_evidence:
                r_sid = rec.get("step_id") if isinstance(rec, dict) else getattr(rec, "step_id", None)
                if r_sid == failed_sid:
                    act_res = (rec.get("action_result") if isinstance(rec, dict) else getattr(rec, "action_result", None)) or {}
                    post_st = (rec.get("post_state") if isinstance(rec, dict) else getattr(rec, "post_state", None)) or {}
                    if act_res.get("dispatched") is True or act_res.get("action_dispatched") is True:
                        dispatch_confirmed = True
                    elif post_st.get("action_dispatched") is True:
                        dispatch_confirmed = True
                    elif act_res.get("status") in ("dispatched", "completed", "passed", "inconclusive", "timeout"):
                        err_msg = str(act_res.get("error", "")).lower()
                        if "waiting for locator" in err_msg or "timeout before dispatch" in err_msg:
                            timeout_before_dispatch = True
                            dispatch_confirmed = False
                        else:
                            dispatch_confirmed = True

        if obs.get("timeout_before_dispatch") is True or "waiting for locator" in expl or "before dispatch" in expl:
            timeout_before_dispatch = True

        if timeout_before_dispatch:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_timeout_before_dispatch",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale="ACTION_TIMEOUT occurred before action dispatch; cannot settle undispatched action.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=["ACTION_TIMEOUT before dispatch does not permit settling."],
            )

        if not dispatch_confirmed:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_unconfirmed_dispatch",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale="Unknown action-dispatch status does not permit settling.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=["Unknown action-dispatch status does not permit settling."],
            )

        # 3. Explicitly inconclusive outcome check
        trans_status = obs.get("transition_status") or obs.get("outcome") or ""
        if isinstance(obs.get("transition_verification"), dict):
            trans_status = obs["transition_verification"].get("outcome") or trans_status

        is_inconclusive = False
        if trans_status == "inconclusive":
            is_inconclusive = True
        elif "inconclusive" in expl:
            is_inconclusive = True
        elif deviation_report.deviation_type == DeviationType.INSUFFICIENT_EVIDENCE.value:
            is_inconclusive = True
        elif execution_evidence:
            for rec in execution_evidence:
                r_sid = rec.get("step_id") if isinstance(rec, dict) else getattr(rec, "step_id", None)
                tv = rec.get("transition_verification") if isinstance(rec, dict) else getattr(rec, "transition_verification", None)
                if r_sid == failed_sid and tv:
                    tv_dict = tv if isinstance(tv, dict) else (tv.to_dict() if hasattr(tv, "to_dict") else {})
                    tv_outcome = tv_dict.get("outcome") or tv_dict.get("status")
                    if tv_outcome == "inconclusive":
                        is_inconclusive = True

        if not is_inconclusive:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_transition_not_inconclusive",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value,
                rationale="Dynamic settling permitted only for explicitly inconclusive transition outcomes.",
                evidence_fingerprint=deviation_report.evidence_fingerprint,
                validation_status="rejected",
                rejection_reasons=["Dynamic settling permitted only for explicitly inconclusive transition outcomes."],
            )

        # 4. Generate bounded passive observation wait step
        settle_sid = f"settle_observation_for_{failed_sid}"
        target_sel = failed_step.action.selector if failed_step.action and failed_step.action.selector else "body"

        revised_wf = SynthesizedWorkflow.from_dict(original_workflow.to_dict())
        settle_step = SynthesizedWorkflowStep(
            step_id=settle_sid,
            name=f"Wait for Settling after {failed_step.name}",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(
                action="wait_for",
                selector=target_sel,
                timeout_ms=3000,
                description=f"Bounded passive observation wait for '{target_sel}'",
            ),
            prerequisites=[failed_sid],
            side_effect=SideEffectClassification.NO_INTERACTION.value,
            read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
            requires_state_transition=False,
            description="Bounded passive observation wait step for dynamic asynchronous settling.",
        )

        revised_wf.steps[settle_sid] = settle_step

        # Repoint downstream steps depending on failed_sid to depend on settle_sid
        for sid, s in revised_wf.steps.items():
            if sid != settle_sid and failed_sid in s.prerequisites:
                s.prerequisites = [p if p != failed_sid else settle_sid for p in s.prerequisites]

        revised_wf.validate_dag()
        revised_wf.reconcile_semantics()

        budget.record_modal_dismissal_proposal()

        return WorkflowRevision(
            revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_settle",
            workflow_id=original_workflow.workflow_id,
            parent_revision_id=parent_rev_id,
            revision_number=rev_num,
            modified_step_ids=[failed_sid],
            inserted_step_ids=[settle_sid],
            strategy_applied=ReplanningStrategy.DYNAMIC_SETTLING.value,
            rationale=f"Insert bounded passive observation wait step ({settle_sid}) for asynchronous settling without repeating original action.",
            supporting_evidence=[f"Confirmed dispatched action with inconclusive settling detected on step '{failed_sid}'"],
            evidence_fingerprint=deviation_report.evidence_fingerprint,
            revised_workflow=revised_wf,
            validation_status="valid",
        )

    # =======================================================================
    # 5. Strict Safety Validation
    # =======================================================================
    def _validate_candidate_revision(
        self,
        candidate: WorkflowRevision,
        original_workflow: SynthesizedWorkflow,
    ) -> tuple[bool, list[str]]:
        """Validate candidate revision against all structural, origin, mutation, and safety invariants."""
        errors: list[str] = []
        rev_wf = candidate.revised_workflow
        if not rev_wf:
            return False, ["Candidate lacks revised workflow object."]

        # 1. DAG validation
        valid_dag, dag_err = rev_wf.validate_dag()
        if not valid_dag:
            errors.append(f"Invalid workflow DAG: {dag_err}")

        # 2. Read-only workflow preservation
        if original_workflow.read_only:
            if not rev_wf.read_only:
                errors.append("Read-only violation: candidate converted a read-only workflow into a mutating workflow.")
            if rev_wf.read_only_assurance in (
                ReadOnlyAssurance.CONSEQUENTIAL_OPERATION.value,
                ReadOnlyAssurance.PERSISTENT_MUTATION.value,
                ReadOnlyAssurance.UNCERTAIN_INTERACTION.value,
            ):
                errors.append(f"Read-only assurance violation: assurance downgraded to '{rev_wf.read_only_assurance}'.")

        # 3. Assertion step preservation (assertions cannot be removed or replaced with actions)
        for sid, orig_step in original_workflow.steps.items():
            if orig_step.step_type == WorkflowStepType.ASSERTION.value:
                if sid not in rev_wf.steps:
                    errors.append(f"Assertion preservation violation: assertion step '{sid}' was removed.")
                elif rev_wf.steps[sid].step_type != WorkflowStepType.ASSERTION.value:
                    errors.append(f"Assertion preservation violation: assertion step '{sid}' was converted to non-assertion.")

        # 4. Step-level safety gate and consequential action check
        effective_base = self.base_url or original_workflow.app_identity or "http://localhost/"
        gate = WorkflowRuntimeSafetyGate(base_url=effective_base, allow_mutations=False if original_workflow.read_only else self.allow_mutations)

        for sid, step in rev_wf.steps.items():
            is_safe, reason = gate.evaluate_safety(step)
            if not is_safe:
                errors.append(f"Safety gate rejection on step '{sid}': {reason}")

            # Unknown side-effects check
            if step.side_effect == SideEffectClassification.UNCERTAIN_INTERACTION.value:
                errors.append(f"Step '{sid}' has UNCERTAIN_INTERACTION side-effect; unknown side effects remain blocked.")

            # Consequential check on read-only workflows
            if original_workflow.read_only:
                if step.side_effect in (SideEffectClassification.PERSISTENT_MUTATION.value, SideEffectClassification.CONSEQUENTIAL.value):
                    errors.append(f"Mutating side-effect '{step.side_effect}' on step '{sid}' in read-only workflow.")

        return len(errors) == 0, errors
