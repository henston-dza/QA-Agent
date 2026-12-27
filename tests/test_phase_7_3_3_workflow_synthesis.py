"""Unit and integration test suite for Phase 7.3.3: First-Class Read-Only and Domain-Agnostic Workflow Synthesis.

Validates:
1. Universal workflow generation driven strictly by ApplicationCapabilityProfile.
2. Distinct step semantics (ACTION, OBSERVATION, ASSERTION, NAVIGATION).
3. Observation & assertion steps do NOT require state transitions.
4. Rich read-only workflows for static informational, portfolio, and documentation sites.
5. Search capability vs Form capability: search inputs do NOT generate false form-validation workflows.
6. Genuine multi-field forms generate safe form-inspection workflows.
7. Side-effect classification: NO_INTERACTION, LOCATION_CHANGE, EPHEMERAL_UI, READ_ONLY_QUERY, UNCERTAIN_INTERACTION.
8. Unknown or POST search requests are NOT automatically classified as read-only.
9. Strict safety: NO financial checkout or payment purchase execution workflows.
10. Evidence gating: Capabilities with confidence < 0.60 or unknown do NOT generate workflows.
11. Evidence grounding: Missing selectors or routes are never invented.
12. DAG validation: Cycle detection, prerequisite existence, root step identification.
13. Semantic deduplication: Same-objective workflows targeting different routes remain distinct.
14. Application-scoped workflow identities prevent collisions across different targets.
15. SPA workflows require technical architecture routing evidence.
16. Backward compatibility with existing models (WorkflowDefinition, WorkflowStep, RunRequest).
"""
from __future__ import annotations

from pathlib import Path
import pytest

from qa_agent.core.models import (
    ApplicationCapabilityProfile,
    CapabilityType,
    DiscoveredCapability,
    FunctionalAction,
    RunRequest,
    SideEffectClassification,
    StepCondition,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    TestCase,
    WorkflowDefinition,
    WorkflowStep,
    WorkflowStepType,
)
from qa_agent.logic.capability_discovery import (
    CapabilityDiscoveryEngine,
    snapshot_from_html,
)
from qa_agent.logic.workflow_synthesizer import WorkflowSynthesizer

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "html"


# ===========================================================================
# 1. Step Semantics & Side-Effect Classification
# ===========================================================================

def test_step_semantics_action_vs_observation():
    """Verify that ACTION/NAVIGATION require state transitions, while OBSERVATION/ASSERTION do not."""
    step_action = SynthesizedWorkflowStep(step_id="s1", name="Click Tab", step_type=WorkflowStepType.ACTION.value)
    step_nav = SynthesizedWorkflowStep(step_id="s2", name="Navigate", step_type=WorkflowStepType.NAVIGATION.value)
    step_obs = SynthesizedWorkflowStep(step_id="s3", name="Observe Title", step_type=WorkflowStepType.OBSERVATION.value)
    step_assert = SynthesizedWorkflowStep(step_id="s4", name="Assert Loaded", step_type=WorkflowStepType.ASSERTION.value)

    assert step_action.requires_state_transition is True
    assert step_nav.requires_state_transition is True
    assert step_obs.requires_state_transition is False
    assert step_assert.requires_state_transition is False


def test_side_effect_classification_distinctions():
    """Verify explicit side effect classifications across navigation, tabs, and observations."""
    step_nav = SynthesizedWorkflowStep(step_id="s1", name="Nav", step_type=WorkflowStepType.NAVIGATION.value)
    step_obs = SynthesizedWorkflowStep(step_id="s2", name="Obs", step_type=WorkflowStepType.OBSERVATION.value)
    step_tab = SynthesizedWorkflowStep(
        step_id="s3",
        name="Tab Click",
        step_type=WorkflowStepType.ACTION.value,
        side_effect=SideEffectClassification.EPHEMERAL_UI.value,
    )

    # Navigation changes location
    assert step_nav.side_effect == SideEffectClassification.LOCATION_CHANGE.value
    # Observation is no interaction
    assert step_obs.side_effect == SideEffectClassification.NO_INTERACTION.value
    # Tab switching is ephemeral UI
    assert step_tab.side_effect == SideEffectClassification.EPHEMERAL_UI.value


def test_unknown_search_behavior_not_automatically_authorized_read_only():
    """Verify POST search or unverified query is NOT automatically marked read_only=True."""
    profile = ApplicationCapabilityProfile(base_url="http://localhost/search-app")
    # Search form with POST method
    profile.capabilities[CapabilityType.SEARCH_ENGINE.value] = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.90,
        evidence_sources=["POST search form"],
        attributes={"search_selector": "input#query", "method": "post"},
    )
    profile.capabilities[CapabilityType.CONTENT_SECTIONS.value] = DiscoveredCapability(
        capability_type=CapabilityType.CONTENT_SECTIONS.value,
        confidence=0.85,
    )

    synthesizer = WorkflowSynthesizer(base_url="http://localhost/search-app")
    workflows = synthesizer.synthesize_workflows(profile)

    search_wf = next(w for w in workflows if w.template_id == "WF-SEARCH-001")
    # POST search is UNCERTAIN, therefore NOT read_only=True
    assert search_wf.read_only is False
    submit_step = search_wf.steps["step_3"]
    assert submit_step.side_effect == SideEffectClassification.UNCERTAIN_INTERACTION.value


# ===========================================================================
# 2. DAG Invariants & Cycle Detection
# ===========================================================================

def test_dag_validation_valid_linear_workflow():
    """Verify valid linear workflow passes DAG validation and computes root steps."""
    steps = {
        "step_1": SynthesizedWorkflowStep(step_id="step_1", name="Nav", step_type=WorkflowStepType.NAVIGATION.value),
        "step_2": SynthesizedWorkflowStep(step_id="step_2", name="Obs", step_type=WorkflowStepType.OBSERVATION.value, prerequisites=["step_1"]),
        "step_3": SynthesizedWorkflowStep(step_id="step_3", name="Assert", step_type=WorkflowStepType.ASSERTION.value, prerequisites=["step_2"]),
    }
    wf = SynthesizedWorkflow(
        workflow_id="WF-01",
        name="Linear Test",
        description="Linear DAG",
        objective="Verify execution order",
        category="informational",
        steps=steps,
    )
    valid, msg = wf.validate_dag()
    assert valid is True
    assert wf.root_step_ids == ["step_1"]


def test_dag_validation_rejects_cycle():
    """Verify that cyclic dependencies are caught and rejected by Kahn's algorithm."""
    steps = {
        "step_1": SynthesizedWorkflowStep(step_id="step_1", name="A", step_type=WorkflowStepType.ACTION.value, prerequisites=["step_2"]),
        "step_2": SynthesizedWorkflowStep(step_id="step_2", name="B", step_type=WorkflowStepType.ACTION.value, prerequisites=["step_1"]),
    }
    wf = SynthesizedWorkflow(
        workflow_id="WF-CYCLE",
        name="Cycle Test",
        description="Cyclic DAG",
        objective="Detect cycle",
        category="test",
        steps=steps,
    )
    valid, msg = wf.validate_dag()
    assert valid is False
    assert "cycle" in msg.lower() or "no root step" in msg.lower()


def test_dag_validation_rejects_non_existent_prerequisite():
    """Verify referencing an invalid prerequisite is caught during validation."""
    steps = {
        "step_1": SynthesizedWorkflowStep(step_id="step_1", name="A", step_type=WorkflowStepType.ACTION.value, prerequisites=["step_phantom"]),
    }
    wf = SynthesizedWorkflow(
        workflow_id="WF-BAD-PREREQ",
        name="Missing Prereq Test",
        description="Invalid prereq",
        objective="Detect missing node",
        category="test",
        steps=steps,
    )
    valid, msg = wf.validate_dag()
    assert valid is False
    assert "non-existent prerequisite" in msg.lower()


# ===========================================================================
# 3. Search Capability vs Form Capability (False-Positive Prevention)
# ===========================================================================

def test_documentation_search_does_not_generate_false_form_workflow():
    """Verify that documentation search does NOT trigger INPUT_FORMS or WF-FORM-001."""
    html = (FIXTURES_DIR / "documentation_site.html").read_text(encoding="utf-8")
    snap = snapshot_from_html(html, url="http://localhost/docs")
    profile = CapabilityDiscoveryEngine().discover_capabilities(snap)

    # 1. Verify capability level: search IS discovered, input_forms is NOT discovered
    assert profile.has_capability(CapabilityType.SEARCH_ENGINE) is True
    assert profile.has_capability(CapabilityType.INPUT_FORMS) is False

    # 2. Verify workflow level: search workflow generated, form workflow suppressed
    synthesizer = WorkflowSynthesizer(base_url="http://localhost/docs")
    workflows = synthesizer.synthesize_workflows(profile)

    template_ids = [w.template_id for w in workflows]
    assert "WF-SEARCH-001" in template_ids
    assert "WF-FORM-001" not in template_ids


def test_genuine_multi_field_form_generates_form_inspection_workflow():
    """Verify that genuine multi-field forms generate WF-FORM-001."""
    html = (FIXTURES_DIR / "form_driven_portal.html").read_text(encoding="utf-8")
    snap = snapshot_from_html(html, url="http://localhost/portal")
    profile = CapabilityDiscoveryEngine().discover_capabilities(snap)

    assert profile.has_capability(CapabilityType.INPUT_FORMS) is True

    synthesizer = WorkflowSynthesizer(base_url="http://localhost/portal")
    workflows = synthesizer.synthesize_workflows(profile)

    template_ids = [w.template_id for w in workflows]
    assert "WF-FORM-001" in template_ids


# ===========================================================================
# 4. Evidence Grounding (Never Invent Selectors / Routes)
# ===========================================================================

def test_missing_search_selector_suppresses_workflow():
    """Verify that search capability without a discovered selector does NOT invent selectors."""
    profile = ApplicationCapabilityProfile(base_url="http://localhost/")
    # Attribute search_selector is missing/empty
    profile.capabilities[CapabilityType.SEARCH_ENGINE.value] = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.85,
        evidence_sources=["Ambiguous search trace"],
        attributes={"search_selector": ""},
    )

    synthesizer = WorkflowSynthesizer(base_url="http://localhost/")
    workflows = synthesizer.synthesize_workflows(profile)
    template_ids = [w.template_id for w in workflows]
    # Must NOT invent arbitrary search selector!
    assert "WF-SEARCH-001" not in template_ids


def test_spa_workflow_requires_technical_architecture_evidence():
    """Verify SPA hash workflow requires concrete client-side routing evidence."""
    # SPA marked True, but with NO hash routes or router links
    profile = ApplicationCapabilityProfile(
        base_url="http://localhost/",
        is_spa=True,
        spa_confidence=0.65,
        spa_indicators=["Framework root detected"],
        discovered_routes=["http://localhost/"],
    )

    synthesizer = WorkflowSynthesizer(base_url="http://localhost/")
    workflows = synthesizer.synthesize_workflows(profile)
    template_ids = [w.template_id for w in workflows]
    # Without hash routing evidence, WF-SPA-001 is suppressed
    assert "WF-SPA-001" not in template_ids


# ===========================================================================
# 5. Semantic Deduplication & Application Scoping
# ===========================================================================

def test_different_routes_generate_distinct_semantic_workflows():
    """Verify same template targeting distinct routes produces distinct workflow definitions."""
    wf1 = SynthesizedWorkflow(
        workflow_id="app:WF-NAV-001",
        template_id="WF-NAV-001",
        app_identity="http://localhost/site",
        name="Nav Traversal",
        description="Desc",
        objective="Traverse navigation",
        category="navigation",
        target_capabilities=["navigation_menu"],
        relevant_routes=["http://localhost/site/about"],
        steps={"s1": SynthesizedWorkflowStep(step_id="s1", name="Nav", step_type="navigation")},
    )
    wf2 = SynthesizedWorkflow(
        workflow_id="app:WF-NAV-002",
        template_id="WF-NAV-001",
        app_identity="http://localhost/site",
        name="Nav Traversal",
        description="Desc",
        objective="Traverse navigation",
        category="navigation",
        target_capabilities=["navigation_menu"],
        relevant_routes=["http://localhost/site/contact"],
        steps={"s1": SynthesizedWorkflowStep(step_id="s1", name="Nav", step_type="navigation")},
    )

    synthesizer = WorkflowSynthesizer(base_url="http://localhost/site")
    collection = []
    added1 = synthesizer._add_if_valid_and_unique(collection, wf1)
    added2 = synthesizer._add_if_valid_and_unique(collection, wf2)

    # Different routes: both must be retained!
    assert added1 is True
    assert added2 is True
    assert len(collection) == 2


def test_different_applications_have_distinct_identities():
    """Verify identical templates for different target applications do NOT collide in identity or deduplication."""
    synthesizer1 = WorkflowSynthesizer(base_url="http://app-one.internal")
    synthesizer2 = WorkflowSynthesizer(base_url="http://app-two.internal")

    profile1 = ApplicationCapabilityProfile(base_url="http://app-one.internal")
    profile1.capabilities[CapabilityType.CONTENT_SECTIONS.value] = DiscoveredCapability(
        capability_type=CapabilityType.CONTENT_SECTIONS.value, confidence=0.90
    )

    profile2 = ApplicationCapabilityProfile(base_url="http://app-two.internal")
    profile2.capabilities[CapabilityType.CONTENT_SECTIONS.value] = DiscoveredCapability(
        capability_type=CapabilityType.CONTENT_SECTIONS.value, confidence=0.90
    )

    wf_list1 = synthesizer1.synthesize_workflows(profile1)
    wf_list2 = synthesizer2.synthesize_workflows(profile2)

    assert len(wf_list1) >= 1
    assert len(wf_list2) >= 1
    # Workflow IDs must be scoped and distinct
    assert wf_list1[0].workflow_id != wf_list2[0].workflow_id
    assert "app_one" in wf_list1[0].workflow_id
    assert "app_two" in wf_list2[0].workflow_id


def test_duplicate_workflow_suppression_on_repeated_snapshots():
    """Verify that equivalent discoveries across repeated snapshots are cleanly suppressed."""
    html = (FIXTURES_DIR / "static_informational.html").read_text(encoding="utf-8")
    snap = snapshot_from_html(html, url="http://localhost/institute")
    profile = CapabilityDiscoveryEngine().discover_capabilities(snap)

    synthesizer = WorkflowSynthesizer(base_url="http://localhost/institute")
    batch_1 = synthesizer.synthesize_workflows(profile)
    assert len(batch_1) >= 3

    batch_2 = synthesizer.synthesize_workflows(profile)
    assert len(batch_2) == 0  # Deduplication gate suppresses duplicates


# ===========================================================================
# 6. E-Commerce Safety (Strictly No Purchases)
# ===========================================================================

def test_ecommerce_store_safety():
    """Verify e-commerce store synthesizes product catalog and cart inspection without payment execution."""
    html = (FIXTURES_DIR / "ecommerce_store.html").read_text(encoding="utf-8")
    snap = snapshot_from_html(html, url="http://localhost/store")
    profile = CapabilityDiscoveryEngine().discover_capabilities(snap)

    synthesizer = WorkflowSynthesizer(base_url="http://localhost/store")
    workflows = synthesizer.synthesize_workflows(profile)

    template_ids = [w.template_id for w in workflows]
    assert "WF-ECOM-001" in template_ids

    for wf in workflows:
        for sid, step in wf.steps.items():
            if step.action:
                sel = (step.action.selector or "").lower()
                desc = (step.action.description or "").lower()
                assert "confirm-order" not in sel
                assert "place-order" not in sel
                assert "pay-button" not in sel
                assert "payment" not in desc or "read" in desc or "zero" in desc


# ===========================================================================
# 7. Backward Compatibility
# ===========================================================================

def test_backward_compatibility_workflow_models():
    """Verify legacy WorkflowDefinition and WorkflowStep continue working without regressions."""
    legacy_step = WorkflowStep(action="click", selector="#btn", value="val", url="/path")
    assert legacy_step.action == "click"

    legacy_wf = WorkflowDefinition(name="legacy_def", steps=[legacy_step], destructive=False)
    assert legacy_wf.name == "legacy_def"
    assert len(legacy_wf.steps) == 1

    req = RunRequest(url="http://localhost:3000", workflow_definitions=[legacy_wf])
    assert len(req.workflow_definitions) == 1
    assert req.workflow_definitions[0].name == "legacy_def"
