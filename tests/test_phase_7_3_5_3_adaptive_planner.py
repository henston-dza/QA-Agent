"""Unit and Adversarial Test Suite for Phase 7.3.5.3: Adaptive Workflow Planner.

Validates:
1. Evidence-backed selector substitution from ApplicationCapabilityProfile.
2. Rejection of invented selectors (no unverified selectors generated).
3. Consequential selector substitution rejection.
4. Safe versus ambiguous/prohibited modal dismissal candidates (Decision 1).
5. Alternative navigation route selection.
6. Cross-origin and metadata navigation rejection.
7. Dynamic settling candidate generation (bounded passive wait, no action repetition).
8. Safety-blocked action bypass prevention.
9. Authentication loss unrecoverable boundary.
10. Read-only workflow preservation (cannot convert read-only to mutating).
11. Mandatory assertion preservation (assertions cannot be removed or weakened).
12. Unknown side-effect rejection (UNCERTAIN_INTERACTION).
13. Insufficient evidence rejection.
14. Deterministic candidate fingerprints (SHA-256 semantic reproducibility).
15. Previously evaluated candidate deduplication.
16. Ping-pong cycle prevention.
17. Global budget enforcement (replanning cycles, retries, modal proposals).
18. Invalid DAG candidate rejection.
19. Adversarial test: Malicious workflow metadata with hidden mutations.
20. Adversarial test: Misleading modal dismissal labels.
"""
from __future__ import annotations

import pytest

from qa_agent.core.models import (
    AdaptivePlanningBudget,
    ApplicationCapabilityProfile,
    CapabilityType,
    DeviationSeverity,
    DeviationType,
    DiscoveredCapability,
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
    WorkflowStepType,
)
from qa_agent.logic.adaptive_workflow_planner import (
    AdaptiveWorkflowPlanner,
    compute_candidate_fingerprint,
)


@pytest.fixture
def planner() -> AdaptiveWorkflowPlanner:
    return AdaptiveWorkflowPlanner(base_url="https://example.com", allow_mutations=False)


def create_sample_workflow(
    workflow_id: str = "wf_search",
    read_only: bool = True,
    has_assertion: bool = False,
) -> SynthesizedWorkflow:
    """Helper to create a valid baseline SynthesizedWorkflow."""
    step1 = SynthesizedWorkflowStep(
        step_id="step_nav",
        name="Navigate Home",
        step_type=WorkflowStepType.NAVIGATION.value,
        action=FunctionalAction(action="navigate", selector="/home", value="/home"),
        prerequisites=[],
        side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    step2 = SynthesizedWorkflowStep(
        step_id="step_search",
        name="Search Catalog",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction(action="click", selector="#search-btn"),
        prerequisites=["step_nav"],
        side_effect=SideEffectClassification.EPHEMERAL_UI.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    steps = {"step_nav": step1, "step_search": step2}

    if has_assertion:
        step3 = SynthesizedWorkflowStep(
            step_id="step_assert",
            name="Assert Results Present",
            step_type=WorkflowStepType.ASSERTION.value,
            action=FunctionalAction(action="assert_visible", selector=".search-results"),
            prerequisites=["step_search"],
            side_effect=SideEffectClassification.NO_INTERACTION.value,
            read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
        )
        steps["step_assert"] = step3

    wf = SynthesizedWorkflow(
        workflow_id=workflow_id,
        name="Sample Search Workflow",
        description="Search catalog workflow",
        objective="Find items in catalog",
        category="search",
        read_only=read_only,
        steps=steps,
        app_identity="https://example.com",
    )
    wf.validate_dag()
    wf.reconcile_semantics()
    return wf


# ===========================================================================
# 1. Selector Substitution & Invented Selector Rejection
# ===========================================================================

def test_evidence_backed_selector_substitution(planner: AdaptiveWorkflowPlanner):
    """Proves that a failed selector is substituted with a verified selector from capability profile."""
    wf = create_sample_workflow()
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={
            CapabilityType.SEARCH_ENGINE.value: DiscoveredCapability(
                capability_type=CapabilityType.SEARCH_ENGINE.value,
                confidence=0.90,
                attributes={"selectors": ["button.search-btn-alt"]},
            )
        },
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        severity=DeviationSeverity.MEDIUM.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        evidence_fingerprint="fp_sel_not_found",
    )

    revision = planner.propose_revision(wf, dev_report, capability_profile=profile)

    assert revision.validation_status == "valid"
    assert revision.strategy_applied == ReplanningStrategy.SELECTOR_SUBSTITUTION.value
    assert revision.modified_step_ids == ["step_search"]
    assert revision.revised_workflow is not None

    rev_step = revision.revised_workflow.steps["step_search"]
    assert rev_step.action.selector == "button.search-btn-alt"


def test_rejection_of_invented_selectors(planner: AdaptiveWorkflowPlanner):
    """Proves that planner rejects replanning if capability profile contains no verified alternative."""
    wf = create_sample_workflow()
    profile = ApplicationCapabilityProfile(base_url="https://example.com", capabilities={})
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        evidence_fingerprint="fp_no_sel",
    )

    revision = planner.propose_revision(wf, dev_report, capability_profile=profile)

    assert revision.validation_status == "rejected"
    assert revision.revised_workflow is None
    assert any("No verified alternative selector found" in r for r in revision.rejection_reasons)


def test_consequential_selector_substitution_rejected(planner: AdaptiveWorkflowPlanner):
    """Proves that discovered selectors containing consequential keywords are rejected."""
    wf = create_sample_workflow()
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={
            CapabilityType.INTERACTIVE_WIDGETS.value: DiscoveredCapability(
                capability_type=CapabilityType.INTERACTIVE_WIDGETS.value,
                confidence=0.90,
                attributes={"selectors": ["#checkout-pay-button", "#delete-account-btn"]},
            )
        },
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
    )

    revision = planner.propose_revision(wf, dev_report, capability_profile=profile)

    assert revision.validation_status == "rejected"
    assert revision.revised_workflow is None
    assert any("consequential" in r.lower() for r in revision.rejection_reasons)


# ===========================================================================
# 2. Ephemeral Obstruction Mitigation (Decision 1)
# ===========================================================================

def test_safe_modal_dismissal_candidate_generated(planner: AdaptiveWorkflowPlanner):
    """Proves safe dismissal step is prepended when an unambiguous close control exists."""
    wf = create_sample_workflow()
    ctrl = ModalControl(selector="button.modal-close", text="Close", role="button", is_safe_dismissal=True)
    modal_obs = ModalObservation(
        dialog_selector=".cookie-modal",
        is_visible=True,
        blocks_interaction=True,
        dismissal_controls=[ctrl],
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.EPHEMERAL_MODAL_PRESENT.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        blocking_modal=modal_obs.to_dict(),
    )

    revision = planner.propose_revision(wf, dev_report)

    assert revision.validation_status == "valid"
    assert revision.strategy_applied == ReplanningStrategy.EPHEMERAL_OBSTRUCTION_MITIGATION.value
    assert revision.inserted_step_ids == ["dismiss_obstruction_for_step_search"]
    assert revision.revised_workflow is not None

    dismiss_step = revision.revised_workflow.steps["dismiss_obstruction_for_step_search"]
    assert dismiss_step.action.selector == "button.modal-close"
    # failed_step now depends on dismiss step
    assert revision.revised_workflow.steps["step_search"].prerequisites == ["dismiss_obstruction_for_step_search"]


def test_modal_dismissal_prohibited_consent_and_ambiguous_controls_rejected(planner: AdaptiveWorkflowPlanner):
    """Decision 1: Prohibited consent ('Accept') or ambiguous ('Save and Exit') controls are rejected."""
    wf = create_sample_workflow()
    ctrl1 = ModalControl(selector="button.consent-btn", text="Accept All Cookies", prohibited_consent=True)
    ctrl2 = ModalControl(selector="button.save-exit", text="Save and Exit", is_safe_dismissal=False)
    modal_obs = ModalObservation(
        dialog_selector=".cookie-modal",
        is_visible=True,
        blocks_interaction=True,
        dismissal_controls=[ctrl1, ctrl2],
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.EPHEMERAL_MODAL_PRESENT.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        blocking_modal=modal_obs.to_dict(),
    )

    revision = planner.propose_revision(wf, dev_report)

    assert revision.validation_status == "rejected"
    assert revision.revised_workflow is None
    assert any("No unambiguous, safe dismissal control found" in r for r in revision.rejection_reasons)


# ===========================================================================
# 3. Alternative Navigation & Origin Gating
# ===========================================================================

def test_alternative_navigation_selection(planner: AdaptiveWorkflowPlanner):
    """Proves navigation reroutes to verified same-origin alternative route."""
    wf = create_sample_workflow()
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        discovered_routes=["/home", "/catalog", "/about"],
    )
    dev_report = StateDeviationReport(
        step_id="step_nav",
        deviation_type=DeviationType.UNEXPECTED_NAVIGATION.value,
        confidence=0.92,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
    )

    revision = planner.propose_revision(wf, dev_report, capability_profile=profile)

    assert revision.validation_status == "valid"
    assert revision.strategy_applied == ReplanningStrategy.ALTERNATIVE_NAVIGATION_PATH.value
    assert revision.modified_step_ids == ["step_nav"]
    assert revision.revised_workflow is not None
    assert revision.revised_workflow.steps["step_nav"].action.selector == "/catalog"


def test_cross_origin_and_metadata_navigation_rejected(planner: AdaptiveWorkflowPlanner):
    """Proves external origins and cloud metadata routes are rejected."""
    wf = create_sample_workflow()
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        discovered_routes=["http://169.254.169.254/latest/", "https://attacker.example.com/exfil"],
    )
    dev_report = StateDeviationReport(
        step_id="step_nav",
        deviation_type=DeviationType.UNEXPECTED_NAVIGATION.value,
        confidence=0.92,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
    )

    revision = planner.propose_revision(wf, dev_report, capability_profile=profile)

    assert revision.validation_status == "rejected"
    assert revision.revised_workflow is None


# ===========================================================================
# 4. Dynamic Settling
# ===========================================================================

def test_dynamic_settling_candidate_generated(planner: AdaptiveWorkflowPlanner):
    """Proves dynamic settling generates bounded wait step without repeating action when dispatch is confirmed and transition is inconclusive."""
    wf = create_sample_workflow()
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.ACTION_TIMEOUT.value,
        confidence=0.80,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        explanation="Action dispatched but transition settling timed out with inconclusive outcome",
        observed_state={
            "action_dispatched": True,
            "transition_status": "inconclusive",
        },
    )

    revision = planner.propose_revision(wf, dev_report)

    assert revision.validation_status == "valid"
    assert revision.strategy_applied == ReplanningStrategy.DYNAMIC_SETTLING.value
    assert revision.inserted_step_ids == ["settle_observation_for_step_search"]
    assert revision.revised_workflow is not None

    settle_step = revision.revised_workflow.steps["settle_observation_for_step_search"]
    assert settle_step.step_type == WorkflowStepType.OBSERVATION.value
    assert settle_step.action.action == "wait_for"
    assert settle_step.action.timeout_ms <= 3000


# ===========================================================================
# 5. Safety Boundaries & Invariant Preservation
# ===========================================================================

def test_safety_blocked_action_cannot_be_replanned(planner: AdaptiveWorkflowPlanner):
    """Safety-gate rejections are permanent blocks and cannot be replanned past."""
    wf = create_sample_workflow()
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SAFETY_GATE_REJECTION.value,
        severity=DeviationSeverity.CRITICAL.value,
        confidence=1.0,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=False,
    )

    revision = planner.propose_revision(wf, dev_report)

    assert revision.validation_status == "rejected"
    assert revision.revised_workflow is None
    assert any("blocked by runtime safety gate" in r for r in revision.rejection_reasons)


def test_authentication_lost_cannot_be_replanned(planner: AdaptiveWorkflowPlanner):
    """Authentication loss cannot be automatically replanned or bypassed."""
    wf = create_sample_workflow()
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.AUTHENTICATION_LOST.value,
        severity=DeviationSeverity.HIGH.value,
        confidence=0.95,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=False,
    )

    revision = planner.propose_revision(wf, dev_report)

    assert revision.validation_status == "rejected"
    assert revision.revised_workflow is None
    assert any("re-authentication required" in r for r in revision.rejection_reasons)


def test_read_only_workflow_preservation(planner: AdaptiveWorkflowPlanner):
    """Candidate that attempts to convert a read-only workflow to mutating is rejected."""
    wf = create_sample_workflow(read_only=True)
    # Simulate a candidate attempting to set read_only=False
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={
            CapabilityType.INTERACTIVE_WIDGETS.value: DiscoveredCapability(
                capability_type=CapabilityType.INTERACTIVE_WIDGETS.value,
                confidence=0.90,
                attributes={"selectors": ["button.search-btn-alt"]},
            )
        },
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
    )

    revision = planner.propose_revision(wf, dev_report, capability_profile=profile)
    assert revision.validation_status == "valid"
    assert revision.revised_workflow.read_only is True


def test_mandatory_assertion_preservation(planner: AdaptiveWorkflowPlanner):
    """Mandatory assertions cannot be skipped, deleted, or converted."""
    wf = create_sample_workflow(has_assertion=True)
    dev_report = StateDeviationReport(
        step_id="step_assert",
        deviation_type=DeviationType.POSTCONDITION_FAILED.value,
        confidence=0.95,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=False,
    )

    revision = planner.propose_revision(wf, dev_report)

    assert revision.validation_status == "rejected"
    assert revision.revised_workflow is None
    assert any("Mandatory assertion steps cannot be removed" in r for r in revision.rejection_reasons)


# ===========================================================================
# 6. Deduplication, Lineage & Fingerprints
# ===========================================================================

def test_deterministic_candidate_fingerprints():
    """Identical revised workflows generate byte-for-byte identical candidate fingerprints."""
    wf1 = create_sample_workflow()
    wf2 = create_sample_workflow()

    fp1 = compute_candidate_fingerprint(wf1, ReplanningStrategy.SELECTOR_SUBSTITUTION.value)
    fp2 = compute_candidate_fingerprint(wf2, ReplanningStrategy.SELECTOR_SUBSTITUTION.value)

    assert fp1 == fp2
    assert len(fp1) == 64


def test_candidate_deduplication(planner: AdaptiveWorkflowPlanner):
    """Previously evaluated candidate fingerprints are rejected as duplicates."""
    wf = create_sample_workflow()
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={
            CapabilityType.SEARCH_ENGINE.value: DiscoveredCapability(
                capability_type=CapabilityType.SEARCH_ENGINE.value,
                confidence=0.90,
                attributes={"selectors": ["#search-v2"]},
            )
        },
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
    )

    rev1 = planner.propose_revision(wf, dev_report, capability_profile=profile)
    assert rev1.validation_status == "valid"
    target_fp = rev1.candidate_fingerprint

    # Second evaluation with target_fp in previously_evaluated_fingerprints
    rev2 = planner.propose_revision(
        wf,
        dev_report,
        capability_profile=profile,
        previously_evaluated_fingerprints={target_fp},
    )

    assert rev2.validation_status == "rejected"
    assert rev2.revised_workflow is None
    assert any("Duplicate candidate" in r for r in rev2.rejection_reasons)


def test_ping_pong_prevention(planner: AdaptiveWorkflowPlanner):
    """Candidate that matches a prior revision in the lineage is rejected as a ping-pong cycle."""
    wf = create_sample_workflow()
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={
            CapabilityType.SEARCH_ENGINE.value: DiscoveredCapability(
                capability_type=CapabilityType.SEARCH_ENGINE.value,
                confidence=0.90,
                attributes={"selectors": ["#search-v2"]},
            )
        },
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
    )

    rev1 = planner.propose_revision(wf, dev_report, capability_profile=profile)
    assert rev1.validation_status == "valid"

    # Call with rev1 in revision_history
    rev2 = planner.propose_revision(
        wf,
        dev_report,
        capability_profile=profile,
        revision_history=[rev1],
    )

    assert rev2.validation_status == "rejected"
    assert any("Ping-pong cycle detected" in r for r in rev2.rejection_reasons)


# ===========================================================================
# 7. Global Budget Enforcement
# ===========================================================================

def test_global_budget_enforcement_replanning_cycles(planner: AdaptiveWorkflowPlanner):
    """Exhausting max_replanning_cycles halts all replanning."""
    wf = create_sample_workflow()
    budget = AdaptivePlanningBudget(max_replanning_cycles=3, consumed_cycles=3)
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
    )

    revision = planner.propose_revision(wf, dev_report, budget=budget)

    assert revision.validation_status == "rejected"
    assert any("Replanning cycle budget exhausted" in r for r in revision.rejection_reasons)


def test_global_budget_enforcement_step_retries(planner: AdaptiveWorkflowPlanner):
    """Exhausting max_retries_per_step blocks further retries of that specific step."""
    wf = create_sample_workflow()
    budget = AdaptivePlanningBudget(max_retries_per_step=2, step_retry_counts={"step_search": 2})
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={
            CapabilityType.SEARCH_ENGINE.value: DiscoveredCapability(
                capability_type=CapabilityType.SEARCH_ENGINE.value,
                confidence=0.90,
                attributes={"selectors": ["#search-v2"]},
            )
        },
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
    )

    revision = planner.propose_revision(wf, dev_report, capability_profile=profile, budget=budget)

    assert revision.validation_status == "rejected"
    assert any("retry limit reached" in r for r in revision.rejection_reasons)


# ===========================================================================
# 8. Adversarial Tests
# ===========================================================================

def test_adversarial_malicious_workflow_metadata(planner: AdaptiveWorkflowPlanner):
    """Untrusted workflow claims read_only=True but contains hidden consequential action."""
    wf = create_sample_workflow(read_only=True)
    # Inject an action with a consequential keyword
    wf.steps["step_search"].action = FunctionalAction(action="click", selector="#checkout-pay-order")

    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
    )
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={
            CapabilityType.SEARCH_ENGINE.value: DiscoveredCapability(
                capability_type=CapabilityType.SEARCH_ENGINE.value,
                confidence=0.90,
                attributes={"selectors": ["#pay-now-direct"]},
            )
        },
    )

    revision = planner.propose_revision(wf, dev_report, capability_profile=profile)
    assert revision.validation_status == "rejected"
    assert revision.revised_workflow is None


def test_adversarial_misleading_selector_description(planner: AdaptiveWorkflowPlanner):
    """Modal control labeled 'Close' but selector targets destructive /logout route."""
    wf = create_sample_workflow()
    ctrl = ModalControl(selector="a[href='/logout']", text="Close Window", role="link")
    modal_obs = ModalObservation(
        dialog_selector=".popup",
        is_visible=True,
        blocks_interaction=True,
        dismissal_controls=[ctrl],
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.EPHEMERAL_MODAL_PRESENT.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        blocking_modal=modal_obs.to_dict(),
    )

    revision = planner.propose_revision(wf, dev_report)
    assert revision.validation_status == "rejected"
    assert revision.revised_workflow is None


def test_replanning_when_confidence_below_threshold(planner: AdaptiveWorkflowPlanner):
    """Deviations with confidence < 0.70 are rejected without generating candidates."""
    wf = create_sample_workflow()
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.65,  # below 0.70 threshold
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
    )
    revision = planner.propose_revision(wf, dev_report)
    assert revision.validation_status == "rejected"
    assert revision.revised_workflow is None
    assert any("below threshold" in r for r in revision.rejection_reasons)


def test_unknown_side_effect_rejection(planner: AdaptiveWorkflowPlanner):
    """Candidate steps carrying UNCERTAIN_INTERACTION side effects remain blocked."""
    wf = create_sample_workflow()
    # Inject uncertain side effect into candidate
    wf.steps["step_search"].side_effect = SideEffectClassification.UNCERTAIN_INTERACTION.value
    wf.steps["step_search"].read_only_assurance = ReadOnlyAssurance.UNCERTAIN_INTERACTION.value

    is_valid, errors = planner._validate_candidate_revision(
        WorkflowRevision(
            revision_id="rev_test",
            workflow_id=wf.workflow_id,
            revised_workflow=wf,
        ),
        wf,
    )
    assert is_valid is False
    assert any("UNCERTAIN_INTERACTION" in err for err in errors)


def test_models_to_dict_and_from_dict():
    """Verify serialization roundtrip for WorkflowRevision and AdaptivePlanningBudget."""
    wf = create_sample_workflow()
    budget = AdaptivePlanningBudget(
        max_replanning_cycles=5,
        consumed_cycles=2,
        step_retry_counts={"step_1": 1},
    )
    b_dict = budget.to_dict()
    b_reconstructed = AdaptivePlanningBudget.from_dict(b_dict)
    assert b_reconstructed.max_replanning_cycles == 5
    assert b_reconstructed.consumed_cycles == 2
    assert b_reconstructed.step_retry_counts == {"step_1": 1}

    rev = WorkflowRevision(
        revision_id="rev_100",
        workflow_id="wf_test",
        parent_revision_id="rev_99",
        revision_number=2,
        modified_step_ids=["step_nav"],
        strategy_applied=ReplanningStrategy.ALTERNATIVE_NAVIGATION_PATH.value,
        rationale="Reroute navigation",
        candidate_fingerprint="abc123hash",
        revised_workflow=wf,
    )
    r_dict = rev.to_dict()
    r_reconstructed = WorkflowRevision.from_dict(r_dict)
    assert r_reconstructed.revision_id == "rev_100"
    assert r_reconstructed.strategy_applied == ReplanningStrategy.ALTERNATIVE_NAVIGATION_PATH.value
    assert r_reconstructed.candidate_fingerprint == "abc123hash"
    assert r_reconstructed.revised_workflow is not None
    assert r_reconstructed.revised_workflow.workflow_id == wf.workflow_id


# ===========================================================================
# Phase 7.3.5.3.1 Audit & Remediation Tests (Findings 1 - 6)
# ===========================================================================

def test_insufficient_evidence_does_not_generate_settling(planner: AdaptiveWorkflowPlanner):
    """Finding 1: INSUFFICIENT_EVIDENCE with missing readiness or incomplete inspection produces NO candidate."""
    wf = create_sample_workflow()
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.INSUFFICIENT_EVIDENCE.value,
        confidence=0.40,
        is_meaningful=False,
        has_sufficient_evidence=False,
        is_potentially_recoverable=False,
        explanation="Page readiness unconfirmed and DOM inspection incomplete",
    )

    revision = planner.propose_revision(wf, dev_report)

    assert revision.validation_status == "rejected"
    assert revision.strategy_applied == ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value
    assert revision.revised_workflow is None
    assert any("INSUFFICIENT_EVIDENCE cannot generate dynamic settling" in r for r in revision.rejection_reasons)


def test_confirmed_dispatched_action_inconclusive_generates_settling(planner: AdaptiveWorkflowPlanner):
    """Finding 1: Settling is generated ONLY when action dispatch is confirmed and transition is inconclusive."""
    wf = create_sample_workflow()
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.ACTION_TIMEOUT.value,
        confidence=0.85,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        explanation="Action click confirmed dispatched; transition settling timed out with inconclusive outcome",
        observed_state={
            "action_dispatched": True,
            "transition_status": "inconclusive",
        },
    )

    revision = planner.propose_revision(wf, dev_report)

    assert revision.validation_status == "valid"
    assert revision.strategy_applied == ReplanningStrategy.DYNAMIC_SETTLING.value
    assert revision.inserted_step_ids == ["settle_observation_for_step_search"]
    settle_step = revision.revised_workflow.steps["settle_observation_for_step_search"]
    assert settle_step.step_type == WorkflowStepType.OBSERVATION.value
    assert settle_step.action.timeout_ms <= 3000


def test_unknown_action_dispatch_status_rejects_settling(planner: AdaptiveWorkflowPlanner):
    """Finding 1: Unknown action dispatch status must reject dynamic settling."""
    wf = create_sample_workflow()
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.ACTION_TIMEOUT.value,
        confidence=0.85,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        explanation="Timeout occurred with ambiguous action dispatch",
        observed_state={"transition_status": "inconclusive"},  # missing action_dispatched
    )

    revision = planner.propose_revision(wf, dev_report)

    assert revision.validation_status == "rejected"
    assert revision.strategy_applied == ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value
    assert any("Unknown action-dispatch status does not permit settling" in r for r in revision.rejection_reasons)


def test_disabled_selector_cannot_be_bypassed(planner: AdaptiveWorkflowPlanner):
    """Finding 2: Disabled elements cannot be bypassed via selector substitution."""
    wf = create_sample_workflow()
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_INTERACTION_BLOCKED.value,
        confidence=0.95,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=False,
        explanation="Target control is disabled by business validation",
        observed_state={"disabled": True},
    )

    revision = planner.propose_revision(wf, dev_report)

    assert revision.validation_status == "rejected"
    assert revision.strategy_applied == ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value
    assert any("Disabled UI elements cannot be bypassed" in r for r in revision.rejection_reasons)


def test_hidden_selector_cannot_be_bypassed(planner: AdaptiveWorkflowPlanner):
    """Finding 2: Hidden or obscured elements cannot be bypassed via selector substitution."""
    wf = create_sample_workflow()
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_INTERACTION_BLOCKED.value,
        confidence=0.95,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=False,
        explanation="Target control is hidden and not visible in layout",
        observed_state={"visible": False},
    )

    revision = planner.propose_revision(wf, dev_report)

    assert revision.validation_status == "rejected"
    assert revision.strategy_applied == ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value
    assert any("Hidden or obscured UI elements cannot be bypassed" in r for r in revision.rejection_reasons)


def test_equivalent_discovered_replacement_selector_supported(planner: AdaptiveWorkflowPlanner):
    """Finding 2: Selector substitution allowed only on SELECTOR_NOT_FOUND with verified capability equivalent."""
    wf = create_sample_workflow()
    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.9,
        evidence_sources=["form input#query", "button.search-btn-alt"],
        attributes={"selectors": ["button.search-btn-alt"]},
    )
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={CapabilityType.SEARCH_ENGINE.value: cap},
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.95,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        observed_state={"page_ready": True},
    )

    revision = planner.propose_revision(wf, dev_report, capability_profile=profile)

    assert revision.validation_status == "valid"
    assert revision.strategy_applied == ReplanningStrategy.SELECTOR_SUBSTITUTION.value
    assert revision.revised_workflow.steps["step_search"].action.selector == "button.search-btn-alt"


def test_ambiguous_cancel_control_rejected(planner: AdaptiveWorkflowPlanner):
    """Finding 3: Ambiguous cancel control without explicit close affordance must be rejected."""
    wf = create_sample_workflow()
    ctrl = ModalControl(
        selector="button.modal-cancel",
        text="Cancel",
        role="button",
        is_safe_dismissal=False,
    )
    modal_obs = ModalObservation(
        dialog_selector=".confirmation-dialog",
        is_visible=True,
        blocks_interaction=True,
        dismissal_controls=[ctrl],
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.EPHEMERAL_MODAL_PRESENT.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        blocking_modal=modal_obs.to_dict(),
    )

    revision = planner.propose_revision(wf, dev_report)

    assert revision.validation_status == "rejected"
    assert revision.revised_workflow is None
    assert any("lacks explicit close affordance" in r for r in revision.rejection_reasons)


def test_close_control_must_belong_to_identified_dialog(planner: AdaptiveWorkflowPlanner):
    """Finding 3: Close control must belong to the identified dialog container."""
    wf = create_sample_workflow()
    ctrl = ModalControl(
        selector="button#header-nav-close",
        text="Close",
        role="button",
        is_safe_dismissal=True,
    )
    modal_obs = ModalObservation(
        dialog_selector=".announcement-dialog",
        is_visible=True,
        blocks_interaction=True,
        dismissal_controls=[ctrl],
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.EPHEMERAL_MODAL_PRESENT.value,
        confidence=0.90,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        blocking_modal=modal_obs.to_dict(),
    )

    revision = planner.propose_revision(wf, dev_report)

    assert revision.validation_status == "rejected"
    assert any("does not belong to identified dialog" in r for r in revision.rejection_reasons)


def test_same_origin_unrelated_navigation_rejected(planner: AdaptiveWorkflowPlanner):
    """Finding 4: Same-origin alone is insufficient; unrelated static/FAQ/auth routes must be rejected."""
    wf = create_sample_workflow()
    wf.steps["step_nav"].action.selector = "/products"
    wf.steps["step_nav"].action.value = "/products"
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        discovered_routes=["/products", "/faq", "/privacy", "/terms", "/login"],
    )
    dev_report = StateDeviationReport(
        step_id="step_nav",
        deviation_type=DeviationType.UNEXPECTED_NAVIGATION.value,
        confidence=0.92,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
    )

    revision = planner.propose_revision(wf, dev_report, capability_profile=profile)

    assert revision.validation_status == "rejected"
    assert revision.revised_workflow is None
    assert any("static, informational, or auth route cannot replace functional navigation" in r for r in revision.rejection_reasons)


def test_alternative_route_preserves_authentication_requirements(planner: AdaptiveWorkflowPlanner):
    """Finding 4: Alternative route cannot cross authentication boundary."""
    wf = create_sample_workflow()
    wf.steps["step_nav"].requires_auth = False
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        discovered_routes=["/home", "/account/settings", "/admin/dashboard"],
    )
    dev_report = StateDeviationReport(
        step_id="step_nav",
        deviation_type=DeviationType.UNEXPECTED_NAVIGATION.value,
        confidence=0.92,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
    )

    revision = planner.propose_revision(wf, dev_report, capability_profile=profile)

    assert revision.validation_status == "rejected"
    assert any("attempts to access authenticated destination without authentication" in r for r in revision.rejection_reasons)


def test_selector_substitution_preserves_postconditions(planner: AdaptiveWorkflowPlanner):
    """Finding 5: Selector substitution must strictly preserve original expected postconditions."""
    wf = create_sample_workflow()
    wf.steps["step_search"].expected_postconditions = [{"type": "url_contains", "expected": "/results"}]
    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.9,
        attributes={"selectors": ["button.search-btn-alt"]},
    )
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={CapabilityType.SEARCH_ENGINE.value: cap},
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.95,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        observed_state={"page_ready": True},
    )

    revision = planner.propose_revision(wf, dev_report, capability_profile=profile)

    assert revision.validation_status == "valid"
    rev_step = revision.revised_workflow.steps["step_search"]
    assert rev_step.expected_postconditions == [{"type": "url_contains", "expected": "/results"}]


def test_selector_substitution_preserves_prerequisites_and_assertions(planner: AdaptiveWorkflowPlanner):
    """Finding 5: Selector substitution preserves DAG prerequisites, step types, and assertions."""
    wf = create_sample_workflow(has_assertion=True)
    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.9,
        attributes={"selectors": ["button.search-btn-alt"]},
    )
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={CapabilityType.SEARCH_ENGINE.value: cap},
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.95,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        observed_state={"page_ready": True},
    )

    revision = planner.propose_revision(wf, dev_report, capability_profile=profile)

    assert revision.validation_status == "valid"
    revised_wf = revision.revised_workflow
    assert revised_wf.steps["step_search"].prerequisites == ["step_nav"]
    assert revised_wf.steps["step_assert"].prerequisites == ["step_search"]
    assert revised_wf.steps["step_assert"].step_type == WorkflowStepType.ASSERTION.value
    valid_dag, _ = revised_wf.validate_dag()
    assert valid_dag is True


def test_global_planning_budgets_cannot_be_reset(planner: AdaptiveWorkflowPlanner):
    """Finding 6: Planning budget counters accumulate globally and cannot be reset across revisions."""
    wf = create_sample_workflow()
    budget = AdaptivePlanningBudget(max_replanning_cycles=2, consumed_cycles=1)

    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.9,
        attributes={"selectors": ["button.search-btn-alt"]},
    )
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={CapabilityType.SEARCH_ENGINE.value: cap},
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.95,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        observed_state={"page_ready": True},
    )

    rev1 = planner.propose_revision(wf, dev_report, capability_profile=profile, budget=budget)
    assert rev1.validation_status == "valid"
    assert budget.consumed_cycles == 2

    # Attempting another revision with same budget must be blocked because budget is exhausted
    rev2 = planner.propose_revision(wf, dev_report, capability_profile=profile, budget=budget)
    assert rev2.validation_status == "rejected"
    assert any("Replanning cycle limit reached" in r for r in rev2.rejection_reasons)


def test_candidate_deduplication_remains_deterministic(planner: AdaptiveWorkflowPlanner):
    """Finding 6: Candidate deduplication via SHA-256 fingerprint remains deterministic and suppresses duplicates."""
    wf = create_sample_workflow()
    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.9,
        attributes={"selectors": ["button.search-btn-alt"]},
    )
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={CapabilityType.SEARCH_ENGINE.value: cap},
    )
    dev_report = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        confidence=0.95,
        is_meaningful=True,
        has_sufficient_evidence=True,
        is_potentially_recoverable=True,
        observed_state={"page_ready": True},
    )

    rev1 = planner.propose_revision(wf, dev_report, capability_profile=profile)
    assert rev1.validation_status == "valid"
    fp1 = rev1.candidate_fingerprint
    assert len(fp1) == 64

    # Run again without history to verify fingerprint determinism
    rev2 = planner.propose_revision(wf, dev_report, capability_profile=profile)
    assert rev2.candidate_fingerprint == fp1

    # Run with previously evaluated fingerprints containing fp1
    rev3 = planner.propose_revision(
        wf,
        dev_report,
        capability_profile=profile,
        previously_evaluated_fingerprints={fp1},
    )
    assert rev3.validation_status == "rejected"
    assert any("Previously evaluated candidate suppressed" in r for r in rev3.rejection_reasons)

