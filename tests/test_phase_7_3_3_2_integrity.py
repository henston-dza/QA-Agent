"""Tests for Phase 7.3.3.2 Integrity Refinement.

Verifies:
1. Precise Search vs. Form Detection:
   - Business fields (request_id, quantity, question_text, customer_name, email_address, etc.)
     are NEVER classified as search inputs.
   - Exact and delimited tokens, semantic search types, and whole-word placeholders ARE
     properly classified as search inputs.
2. Read-Only Assurance vs. HTTP Method:
   - GET search queries without established safe policy are categorized as
     OBSERVED_GET_ONLY and UNCERTAIN_INTERACTION, not CONFIRMED_READ_ONLY.
   - Workflows with established safe query policies achieve CONFIRMED_READ_ONLY.
   - Pure structural and observational workflows are CONFIRMED_READ_ONLY.
3. Complete Semantic Workflow Signatures:
   - Workflows with different expected values (e.g. H1 == 'About Us' vs H1 == 'Our Services')
     generate distinct signatures and both survive deduplication.
   - Workflows with different action parameters, prerequisites, routes, or app identities
     generate distinct signatures.
   - Identical workflows across repeated snapshots are safely suppressed.
   - Sensitive action values are redacted in semantic signatures.
"""
from __future__ import annotations

import copy
import pytest

from qa_agent.core.models import (
    ApplicationCapabilityProfile,
    CapabilityType,
    DiscoveredCapability,
    FunctionalAction,
    PageSnapshot,
    ReadOnlyAssurance,
    SideEffectClassification,
    StepCondition,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowStepType,
)
from qa_agent.logic.capability_discovery import (
    CapabilityDiscoveryEngine,
    is_search_input,
)
from qa_agent.logic.workflow_synthesizer import WorkflowSynthesizer


# ===========================================================================
# Finding 1: Precise Search vs Form Field Classification
# ===========================================================================

def test_business_fields_not_classified_as_search_inputs():
    """Verify ordinary business fields are never misclassified as search inputs.
    
    Substrings like 'q' inside request_id, quantity, question_text, customer_name,
    or email_address must NOT trigger is_search_input=True.
    """
    business_inputs = [
        {"name": "request_id", "id": "req-id", "type": "text", "placeholder": "Enter request ID"},
        {"name": "quantity", "id": "item-qty", "type": "number", "placeholder": "Qty (1-99)"},
        {"name": "question_text", "id": "faq-q", "type": "text", "placeholder": "Your Question"},
        {"name": "customer_name", "id": "cust-name", "type": "text", "placeholder": "Full Name"},
        {"name": "email_address", "id": "user-email", "type": "email", "placeholder": "name@example.com"},
        {"name": "account_number", "id": "acct-num", "type": "text", "placeholder": "Account #"},
        {"name": "item_sku", "id": "sku-field", "type": "text", "placeholder": "SKU"},
        {"name": "shipping_zip", "id": "zip", "type": "text", "placeholder": "Postal Code"},
    ]

    for inp in business_inputs:
        assert is_search_input(inp) is False, f"Field '{inp['name']}' incorrectly classified as search input!"


def test_search_inputs_accurately_classified():
    """Verify genuine search inputs are correctly identified."""
    valid_search_inputs = [
        {"name": "q", "id": "search-box", "type": "text", "placeholder": "Search..."},
        {"name": "query", "id": "search-input", "type": "text", "placeholder": "Search site"},
        {"name": "search", "id": "q", "type": "text", "placeholder": "Find articles"},
        {"name": "site_search", "id": "top-search", "type": "text", "placeholder": "Search articles"},
        {"name": "krypton-search", "id": "search", "type": "text", "placeholder": "Documentation search"},
        {"name": "custom_search", "id": "search", "type": "text", "placeholder": ""},
        {"name": "filter", "id": "filter-input", "type": "search", "placeholder": "Filter items"},
        {"name": "any_name", "id": "any_id", "type": "text", "placeholder": "Search the knowledge base"},
    ]

    for inp in valid_search_inputs:
        assert is_search_input(inp) is True, f"Search input '{inp}' failed classification!"


def test_business_fields_create_input_forms_not_search_capability():
    """Verify a snapshot with only business fields discovers INPUT_FORMS and NOT SEARCH_ENGINE."""
    snap = PageSnapshot(
        url="http://localhost/order-status",
        title="Check Order Status",
        forms=1,
        inputs=[
            {"name": "request_id", "type": "text", "placeholder": "Request ID"},
            {"name": "customer_name", "type": "text", "placeholder": "Customer Name"},
            {"name": "email_address", "type": "email", "placeholder": "Email Address"},
            {"name": "quantity", "type": "number", "placeholder": "Units"},
        ],
        forms_detail=[{
            "action": "/api/orders/lookup",
            "method": "post",
            "input_count": 4,
            "inputs": [
                {"name": "request_id", "type": "text"},
                {"name": "customer_name", "type": "text"},
                {"name": "email_address", "type": "email"},
                {"name": "quantity", "type": "number"},
            ],
        }],
    )

    engine = CapabilityDiscoveryEngine()
    profile = engine.discover_capabilities(snap)

    # INPUT_FORMS must be discovered
    assert profile.has_capability(CapabilityType.INPUT_FORMS) is True
    # SEARCH_ENGINE must NOT be discovered
    assert profile.has_capability(CapabilityType.SEARCH_ENGINE) is False


# ===========================================================================
# Finding 2: Read-Only Assurance vs. HTTP Method
# ===========================================================================

def test_observed_get_search_not_confirmed_read_only():
    """Verify GET search query without established safe policy is classified as OBSERVED_GET_ONLY."""
    profile = ApplicationCapabilityProfile(base_url="http://localhost/search-app")
    profile.capabilities[CapabilityType.SEARCH_ENGINE.value] = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.90,
        evidence_sources=["Standard GET search form"],
        attributes={"search_selector": "input#search-box", "method": "get"},
    )

    synthesizer = WorkflowSynthesizer(base_url="http://localhost/search-app")
    workflows = synthesizer.synthesize_workflows(profile)

    search_wf = next(w for w in workflows if w.template_id == "WF-SEARCH-001")

    # Workflow level: unverified GET is OBSERVED_GET_ONLY, read_only=False, risk=medium
    assert search_wf.read_only_assurance == ReadOnlyAssurance.OBSERVED_GET_ONLY.value
    assert search_wf.read_only is False
    assert search_wf.risk_level == "medium"

    # Step level: submit step must have side_effect=UNCERTAIN_INTERACTION and assurance=OBSERVED_GET_ONLY
    submit_step = search_wf.steps["step_3"]
    assert submit_step.side_effect == SideEffectClassification.UNCERTAIN_INTERACTION.value
    assert submit_step.read_only_assurance == ReadOnlyAssurance.OBSERVED_GET_ONLY.value


def test_established_safe_policy_search_is_confirmed_read_only():
    """Verify search query WITH established safe policy is classified as CONFIRMED_READ_ONLY."""
    profile = ApplicationCapabilityProfile(base_url="http://localhost/search-app")
    profile.capabilities[CapabilityType.SEARCH_ENGINE.value] = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.95,
        evidence_sources=["Verified read-only catalog query"],
        attributes={"search_selector": "input#search-box", "method": "get", "safe_policy": True},
    )

    synthesizer = WorkflowSynthesizer(base_url="http://localhost/search-app")
    workflows = synthesizer.synthesize_workflows(profile)

    search_wf = next(w for w in workflows if w.template_id == "WF-SEARCH-001")

    # Established safe policy confirms read-only status
    assert search_wf.read_only_assurance == ReadOnlyAssurance.CONFIRMED_READ_ONLY.value
    assert search_wf.read_only is True
    assert search_wf.risk_level == "low"

    submit_step = search_wf.steps["step_3"]
    assert submit_step.side_effect == SideEffectClassification.READ_ONLY_QUERY.value
    assert submit_step.read_only_assurance == ReadOnlyAssurance.CONFIRMED_READ_ONLY.value


def test_structural_and_observational_templates_are_confirmed_read_only():
    """Verify all pure structural and observational workflow templates are CONFIRMED_READ_ONLY."""
    profile = ApplicationCapabilityProfile(
        base_url="http://localhost/",
        discovered_routes=["http://localhost/", "http://localhost/about"],
        is_spa=True,
        spa_confidence=0.85,
    )
    # Enable all capabilities
    for cap_type in [
        CapabilityType.CONTENT_SECTIONS,
        CapabilityType.NAVIGATION_MENU,
        CapabilityType.MEDIA_GALLERY,
        CapabilityType.INTERNAL_LINKS,
        CapabilityType.DATA_TABLES,
        CapabilityType.INPUT_FORMS,
        CapabilityType.INTERACTIVE_WIDGETS,
        CapabilityType.DASHBOARD_PANELS,
        CapabilityType.SHOPPING_CART,
        CapabilityType.AUTHENTICATION,
    ]:
        profile.capabilities[cap_type.value] = DiscoveredCapability(
            capability_type=cap_type.value,
            confidence=0.90,
            attributes={"table_count": 2, "input_count": 2, "cart_routes": ["/cart"]},
        )
    profile.primary_category = "documentation"

    synthesizer = WorkflowSynthesizer(base_url="http://localhost/")
    workflows = synthesizer.synthesize_workflows(profile)

    read_only_templates = {
        "WF-INFO-001", "WF-NAV-001", "WF-MEDIA-001", "WF-LINKS-001",
        "WF-DIAG-001", "WF-DOC-001", "WF-TABLE-001", "WF-FORM-001",
        "WF-SPA-001", "WF-WIDGET-001", "WF-DASH-001", "WF-ECOM-001", "WF-AUTH-001",
    }

    for wf in workflows:
        if wf.template_id in read_only_templates:
            assert wf.read_only is True, f"{wf.template_id} should be read_only=True"
            assert wf.read_only_assurance == ReadOnlyAssurance.CONFIRMED_READ_ONLY.value, (
                f"{wf.template_id} should be CONFIRMED_READ_ONLY"
            )
            assert wf.risk_level == "low", f"{wf.template_id} risk_level should be 'low'"


# ===========================================================================
# Finding 3: Complete Semantic Workflow Signatures & Outcome Discrimination
# ===========================================================================

def test_semantic_signature_distinguishes_different_headings_on_same_route():
    """Verify Workflow A (H1 == 'About Us') and Workflow B (H1 == 'Our Services') do NOT collide.
    
    The deduplication signature MUST inspect expected_value on preconditions/postconditions.
    """
    synthesizer = WorkflowSynthesizer(base_url="http://localhost/")
    collection: list[SynthesizedWorkflow] = []

    def make_heading_wf(expected_heading: str, wf_id: str) -> SynthesizedWorkflow:
        steps = {
            "step_1": SynthesizedWorkflowStep(
                step_id="step_1",
                name="Navigate",
                step_type=WorkflowStepType.NAVIGATION.value,
                action=FunctionalAction(action="navigate", selector="http://localhost/page"),
                prerequisites=[],
            ),
            "step_2": SynthesizedWorkflowStep(
                step_id="step_2",
                name="Assert Heading",
                step_type=WorkflowStepType.ASSERTION.value,
                action=FunctionalAction(action="assert_visible", selector="h1", expected=expected_heading),
                prerequisites=["step_1"],
                expected_postconditions=[
                    StepCondition(condition_type="text_present", target="h1", expected_value=expected_heading)
                ],
            ),
        }
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id="WF-INFO-001",
            app_identity="http://localhost/",
            name=f"Heading Audit: {expected_heading}",
            description="Audit heading text",
            objective="Confirm page heading renders expected text",
            category="informational",
            target_capabilities=[CapabilityType.CONTENT_SECTIONS.value],
            read_only=True,
            read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
            steps=steps,
            relevant_routes=["http://localhost/page"],
        )

    wf_a = make_heading_wf("About Us", "wf_about")
    wf_b = make_heading_wf("Our Services", "wf_services")

    added_a = synthesizer._add_if_valid_and_unique(collection, wf_a)
    added_b = synthesizer._add_if_valid_and_unique(collection, wf_b)

    assert added_a is True, "Workflow A should be accepted"
    assert added_b is True, "Workflow B should be accepted and NOT dropped as a duplicate of A"
    assert len(collection) == 2


def test_semantic_signature_distinguishes_different_action_parameters():
    """Verify workflows with identical step types but different action values remain distinct."""
    synthesizer = WorkflowSynthesizer(base_url="http://localhost/")
    collection: list[SynthesizedWorkflow] = []

    def make_action_wf(fill_value: str, wf_id: str) -> SynthesizedWorkflow:
        steps = {
            "step_1": SynthesizedWorkflowStep(
                step_id="step_1",
                name="Fill Input",
                step_type=WorkflowStepType.ACTION.value,
                action=FunctionalAction(action="fill", selector="#filter", value=fill_value),
                prerequisites=[],
            ),
        }
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id="WF-CUSTOM-001",
            app_identity="http://localhost/",
            name="Filter",
            description="Filter test",
            objective="Test filter interaction",
            category="web_application",
            steps=steps,
            relevant_routes=["http://localhost/"],
        )

    wf_1 = make_action_wf("electronics", "wf_1")
    wf_2 = make_action_wf("apparel", "wf_2")

    assert synthesizer._add_if_valid_and_unique(collection, wf_1) is True
    assert synthesizer._add_if_valid_and_unique(collection, wf_2) is True
    assert len(collection) == 2


def test_semantic_signature_distinguishes_different_prerequisites():
    """Verify workflows with identical steps but different prerequisite graphs remain distinct."""
    synthesizer = WorkflowSynthesizer(base_url="http://localhost/")
    collection: list[SynthesizedWorkflow] = []

    steps_linear = {
        "step_1": SynthesizedWorkflowStep(step_id="step_1", name="Nav", step_type=WorkflowStepType.NAVIGATION.value, action=FunctionalAction(action="navigate", selector="http://localhost/")),
        "step_2": SynthesizedWorkflowStep(step_id="step_2", name="Obs 1", step_type=WorkflowStepType.OBSERVATION.value, action=FunctionalAction(action="record_text", selector="h1"), prerequisites=["step_1"]),
        "step_3": SynthesizedWorkflowStep(step_id="step_3", name="Obs 2", step_type=WorkflowStepType.OBSERVATION.value, action=FunctionalAction(action="record_text", selector="h2"), prerequisites=["step_2"]),
    }
    wf_linear = SynthesizedWorkflow(
        workflow_id="wf_linear", template_id="WF-DAG-001", app_identity="http://localhost/",
        name="Linear Flow", description="desc", objective="Test DAG", category="informational",
        steps=steps_linear, relevant_routes=["http://localhost/"],
    )

    steps_branch = {
        "step_1": SynthesizedWorkflowStep(step_id="step_1", name="Nav", step_type=WorkflowStepType.NAVIGATION.value, action=FunctionalAction(action="navigate", selector="http://localhost/")),
        "step_2": SynthesizedWorkflowStep(step_id="step_2", name="Obs 1", step_type=WorkflowStepType.OBSERVATION.value, action=FunctionalAction(action="record_text", selector="h1"), prerequisites=["step_1"]),
        "step_3": SynthesizedWorkflowStep(step_id="step_3", name="Obs 2", step_type=WorkflowStepType.OBSERVATION.value, action=FunctionalAction(action="record_text", selector="h2"), prerequisites=["step_1"]), # Depends on step_1, not step_2
    }
    wf_branch = SynthesizedWorkflow(
        workflow_id="wf_branch", template_id="WF-DAG-001", app_identity="http://localhost/",
        name="Linear Flow", description="desc", objective="Test DAG", category="informational",
        steps=steps_branch, relevant_routes=["http://localhost/"],
    )

    assert synthesizer._add_if_valid_and_unique(collection, wf_linear) is True
    assert synthesizer._add_if_valid_and_unique(collection, wf_branch) is True
    assert len(collection) == 2


def test_duplicate_workflow_suppressed_on_identical_signature():
    """Verify an exact duplicate workflow is suppressed on repeated additions."""
    synthesizer = WorkflowSynthesizer(base_url="http://localhost/")
    collection: list[SynthesizedWorkflow] = []

    profile = ApplicationCapabilityProfile(base_url="http://localhost/")
    profile.capabilities[CapabilityType.CONTENT_SECTIONS.value] = DiscoveredCapability(
        capability_type=CapabilityType.CONTENT_SECTIONS.value, confidence=0.85
    )

    wfs1 = synthesizer.synthesize_workflows(profile)
    assert len(wfs1) >= 1

    # Adding the identical workflow again to the same synthesizer instance must return False
    wf_duplicate = copy.deepcopy(wfs1[0])
    added_again = synthesizer._add_if_valid_and_unique(collection, wf_duplicate)
    assert added_again is False


def test_sensitive_values_redacted_in_semantic_signature():
    """Verify credentials or sensitive values in action parameters are redacted before signing."""
    synthesizer = WorkflowSynthesizer(base_url="http://localhost/")
    collection: list[SynthesizedWorkflow] = []

    raw_password = "SuperSecretPassword123!"
    steps = {
        "step_1": SynthesizedWorkflowStep(
            step_id="step_1",
            name="Fill Password",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="fill", selector="#password", value=raw_password, description=f"Using {raw_password}"),
            prerequisites=[],
            expected_postconditions=[
                StepCondition(condition_type="element_visible", target="#password", expected_value=raw_password)
            ],
        ),
    }
    wf = SynthesizedWorkflow(
        workflow_id="wf_sensitive",
        template_id="WF-SENS-001",
        app_identity="http://localhost/",
        name="Sensitive Auth Step",
        description="Password entry",
        objective="Verify password entry",
        category="web_application",
        steps=steps,
        relevant_routes=["http://localhost/login"],
    )

    added = synthesizer._add_if_valid_and_unique(collection, wf)
    assert added is True

    # Inspect internal set of signatures to verify raw password is NOT present
    for sig in synthesizer._synthesized_signatures:
        sig_str = str(sig)
        assert raw_password not in sig_str, "Raw password leaked into workflow semantic signature!"
        assert "[REDACTED]" in sig_str, "Redacted token placeholder expected in signature"


# ===========================================================================
# Specific Audit Invariants: Form, Auth, Cart & Step-Level Reconciliations
# ===========================================================================

def test_form_inspection_vs_form_submission_read_only_assurance():
    """Verify observational form inspection is confirmed read-only, but form submission is NOT."""
    profile = ApplicationCapabilityProfile(base_url="http://localhost/forms")
    profile.capabilities[CapabilityType.INPUT_FORMS.value] = DiscoveredCapability(
        capability_type=CapabilityType.INPUT_FORMS.value,
        confidence=0.90,
        attributes={"input_count": 3, "fields": ["customer_name", "email_address", "inquiry"]},
    )

    synthesizer = WorkflowSynthesizer(base_url="http://localhost/forms")
    workflows = synthesizer.synthesize_workflows(profile)
    form_wf = next(w for w in workflows if w.template_id == "WF-FORM-001")

    # Observational form inspection (focus/blur only) is confirmed read-only
    assert form_wf.read_only is True
    assert form_wf.read_only_assurance == ReadOnlyAssurance.CONFIRMED_READ_ONLY.value
    assert form_wf.risk_level == "low"

    # Contrast with a mutative form submission workflow
    mutative_steps = {
        "step_1": SynthesizedWorkflowStep(
            step_id="step_1",
            name="Submit Form Data",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="submit", selector="form#contact-form"),
            prerequisites=[],
            side_effect=SideEffectClassification.PERSISTENT_MUTATION.value,
        )
    }
    submission_wf = SynthesizedWorkflow(
        workflow_id="wf_submit",
        template_id="WF-FORM-SUBMIT",
        app_identity="http://localhost/forms",
        name="Submit Form",
        description="Submit contact form",
        objective="Submit form to backend",
        category="form_driven",
        steps=mutative_steps,
        read_only=True,  # Intentionally claiming read_only to test reconciliation!
    )
    # validate_dag must reconcile and force read_only=False
    valid, _ = submission_wf.validate_dag()
    assert valid is True
    assert submission_wf.read_only is False
    assert submission_wf.read_only_assurance == ReadOnlyAssurance.PERSISTENT_MUTATION.value
    assert submission_wf.risk_level == "high"


def test_auth_inspection_vs_auth_action_read_only_assurance():
    """Verify session indicators inspection is confirmed read-only, while login/logout actions are NOT."""
    profile = ApplicationCapabilityProfile(base_url="http://localhost/")
    profile.capabilities[CapabilityType.AUTHENTICATION.value] = DiscoveredCapability(
        capability_type=CapabilityType.AUTHENTICATION.value,
        confidence=0.90,
    )

    synthesizer = WorkflowSynthesizer(base_url="http://localhost/")
    workflows = synthesizer.synthesize_workflows(profile)
    auth_wf = next(w for w in workflows if w.template_id == "WF-AUTH-001")

    # Passive session observation is confirmed read-only
    assert auth_wf.read_only is True
    assert auth_wf.read_only_assurance == ReadOnlyAssurance.CONFIRMED_READ_ONLY.value

    # Contrast with an authentication logout action workflow
    action_steps = {
        "step_1": SynthesizedWorkflowStep(
            step_id="step_1",
            name="Click Logout",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="#btn-logout"),
            prerequisites=[],
            side_effect=SideEffectClassification.PERSISTENT_MUTATION.value,
        )
    }
    logout_wf = SynthesizedWorkflow(
        workflow_id="wf_logout",
        template_id="WF-AUTH-LOGOUT",
        app_identity="http://localhost/",
        name="Logout Action",
        description="Execute user logout",
        objective="Terminate session",
        category="web_application",
        steps=action_steps,
        read_only=True,  # Erroneous initial claim
    )
    logout_wf.validate_dag()
    assert logout_wf.read_only is False
    assert logout_wf.read_only_assurance == ReadOnlyAssurance.PERSISTENT_MUTATION.value


def test_cart_inspection_vs_cart_mutation_read_only_assurance():
    """Verify viewing cart drawer is confirmed read-only, while mutating cart is NOT."""
    profile = ApplicationCapabilityProfile(base_url="http://localhost/store")
    profile.capabilities[CapabilityType.SHOPPING_CART.value] = DiscoveredCapability(
        capability_type=CapabilityType.SHOPPING_CART.value,
        confidence=0.90,
        attributes={"cart_routes": ["/cart"]},
    )

    synthesizer = WorkflowSynthesizer(base_url="http://localhost/store")
    workflows = synthesizer.synthesize_workflows(profile)
    cart_wf = next(w for w in workflows if w.template_id == "WF-ECOM-001")

    # Catalog & cart drawer inspection is confirmed read-only
    assert cart_wf.read_only is True
    assert cart_wf.read_only_assurance == ReadOnlyAssurance.CONFIRMED_READ_ONLY.value

    # Contrast with mutating cart (Add to Cart)
    mutative_steps = {
        "step_1": SynthesizedWorkflowStep(
            step_id="step_1",
            name="Add Product to Cart",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector=".btn-add-to-cart"),
            prerequisites=[],
            side_effect=SideEffectClassification.PERSISTENT_MUTATION.value,
        )
    }
    add_cart_wf = SynthesizedWorkflow(
        workflow_id="wf_add_cart",
        template_id="WF-ECOM-MUTATE",
        app_identity="http://localhost/store",
        name="Add to Cart",
        description="Add product item to cart",
        objective="Mutate shopping basket",
        category="e_commerce",
        steps=mutative_steps,
        read_only=True,  # Erroneous initial claim
    )
    add_cart_wf.validate_dag()
    assert add_cart_wf.read_only is False
    assert add_cart_wf.read_only_assurance == ReadOnlyAssurance.PERSISTENT_MUTATION.value


def test_uncertain_or_consequential_step_cannot_report_confirmed_read_only():
    """Verify consequential (checkout/payment) or uncertain steps prevent confirmed read-only status."""
    # Consequential step (payment / checkout execution)
    consequential_steps = {
        "step_1": SynthesizedWorkflowStep(
            step_id="step_1",
            name="Execute Payment",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="#btn-pay"),
            prerequisites=[],
            side_effect=SideEffectClassification.CONSEQUENTIAL.value,
        )
    }
    pay_wf = SynthesizedWorkflow(
        workflow_id="wf_pay",
        template_id="WF-PAY-001",
        app_identity="http://localhost/",
        name="Payment Execution",
        description="Pay",
        objective="Complete order",
        category="e_commerce",
        steps=consequential_steps,
        read_only=True,  # Erroneous initial claim
    )
    pay_wf.validate_dag()
    assert pay_wf.read_only is False
    assert pay_wf.read_only_assurance == ReadOnlyAssurance.CONSEQUENTIAL_OPERATION.value
    assert pay_wf.risk_level == "high"

    # Uncertain step
    uncertain_steps = {
        "step_1": SynthesizedWorkflowStep(
            step_id="step_1",
            name="Trigger Unknown Endpoint",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="#btn-trigger"),
            prerequisites=[],
            side_effect=SideEffectClassification.UNCERTAIN_INTERACTION.value,
        )
    }
    uncertain_wf = SynthesizedWorkflow(
        workflow_id="wf_uncertain",
        template_id="WF-UNC-001",
        app_identity="http://localhost/",
        name="Uncertain Interaction",
        description="Uncertain",
        objective="Test uncertain endpoint",
        category="web_application",
        steps=uncertain_steps,
        read_only=True,  # Erroneous initial claim
    )
    uncertain_wf.validate_dag()
    assert uncertain_wf.read_only is False
    assert uncertain_wf.read_only_assurance == ReadOnlyAssurance.UNCERTAIN_INTERACTION.value
    assert uncertain_wf.risk_level == "medium"


def test_semantic_signature_distinguishes_alternative_steps():
    """Verify workflows with different alternative step recovery structures generate distinct signatures."""
    synthesizer = WorkflowSynthesizer(base_url="http://localhost/")
    collection: list[SynthesizedWorkflow] = []

    steps_a = {
        "step_1": SynthesizedWorkflowStep(
            step_id="step_1",
            name="Click Primary",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="#btn-primary"),
            prerequisites=[],
            alternative_step_ids=["step_alt"],
        ),
        "step_alt": SynthesizedWorkflowStep(
            step_id="step_alt",
            name="Click Fallback",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="#btn-fallback"),
            prerequisites=[],
        ),
    }
    wf_a = SynthesizedWorkflow(
        workflow_id="wf_with_alt", template_id="WF-ALT-001", app_identity="http://localhost/",
        name="Flow With Alternative", description="desc", objective="Test alternatives", category="web_application",
        steps=steps_a, relevant_routes=["http://localhost/"],
    )

    steps_b = {
        "step_1": SynthesizedWorkflowStep(
            step_id="step_1",
            name="Click Primary",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="#btn-primary"),
            prerequisites=[],
            alternative_step_ids=[],  # No alternative
        ),
        "step_alt": SynthesizedWorkflowStep(
            step_id="step_alt",
            name="Click Fallback",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="#btn-fallback"),
            prerequisites=[],
        ),
    }
    wf_b = SynthesizedWorkflow(
        workflow_id="wf_without_alt", template_id="WF-ALT-001", app_identity="http://localhost/",
        name="Flow With Alternative", description="desc", objective="Test alternatives", category="web_application",
        steps=steps_b, relevant_routes=["http://localhost/"],
    )

    assert synthesizer._add_if_valid_and_unique(collection, wf_a) is True
    assert synthesizer._add_if_valid_and_unique(collection, wf_b) is True
    assert len(collection) == 2


def test_semantic_signature_distinguishes_transition_requirements():
    """Verify workflows differing only in requires_state_transition generate distinct signatures."""
    synthesizer = WorkflowSynthesizer(base_url="http://localhost/")
    collection: list[SynthesizedWorkflow] = []

    steps_trans_true = {
        "step_1": SynthesizedWorkflowStep(
            step_id="step_1",
            name="Action Step",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="#btn"),
            prerequisites=[],
            requires_state_transition=True,
        )
    }
    wf_true = SynthesizedWorkflow(
        workflow_id="wf_trans_true", template_id="WF-TRANS-001", app_identity="http://localhost/",
        name="Flow", description="desc", objective="Test transitions", category="web_application",
        steps=steps_trans_true, relevant_routes=["http://localhost/"],
    )

    steps_trans_false = {
        "step_1": SynthesizedWorkflowStep(
            step_id="step_1",
            name="Action Step",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="#btn"),
            prerequisites=[],
            requires_state_transition=False,
        )
    }
    wf_false = SynthesizedWorkflow(
        workflow_id="wf_trans_false", template_id="WF-TRANS-001", app_identity="http://localhost/",
        name="Flow", description="desc", objective="Test transitions", category="web_application",
        steps=steps_trans_false, relevant_routes=["http://localhost/"],
    )

    assert synthesizer._add_if_valid_and_unique(collection, wf_true) is True
    assert synthesizer._add_if_valid_and_unique(collection, wf_false) is True
    assert len(collection) == 2


