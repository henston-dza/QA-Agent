"""Universal Multi-Step Workflow Synthesizer.

Converts an ApplicationCapabilityProfile produced by the CapabilityDiscoveryEngine
into meaningful, structured, multi-step testing workflow definitions (DAGs).

Guiding Principles:
1. Universal & Agnostic: Synthesizes workflows based strictly on actual discovered
   capabilities (informational, portfolio, documentation, forms, SPAs, e-commerce).
2. First-Class Read-Only Support: Non-transactional websites receive rich multi-step
   read-only workflows (navigation, content hierarchy, link health, media, error budgets).
3. Explicit Step Semantics & Side Effects: Distinguishes ACTION, OBSERVATION, ASSERTION,
   and NAVIGATION. Observation and assertion steps do NOT require a state transition.
   Side effects are classified as NO_INTERACTION, LOCATION_CHANGE, EPHEMERAL_UI,
   READ_ONLY_QUERY, UNCERTAIN_INTERACTION, PERSISTENT_MUTATION, or CONSEQUENTIAL.
4. DAG Dependency Validation: Every workflow must form a valid, cycle-free DAG with
   resolved prerequisites and identifiable root steps.
5. Strict Safety: Never generates financial transactions, order placements, or real
   destructive form submissions.
6. Evidence-Grounded: Never invents unobserved routes, selectors, or form controls.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from qa_agent.core.models import (
    ApplicationCapabilityProfile,
    CapabilityType,
    FunctionalAction,
    ReadOnlyAssurance,
    SideEffectClassification,
    StepCondition,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowStepType,
)
from qa_agent.core.redaction import redact_text
from qa_agent.logic.safety import is_workflow_mutation_authorized, same_origin


def _compute_app_scope(url: str) -> str:
    """Extract a canonical, normalized application identifier from origin/URL."""
    if not url:
        return "app"
    parsed = urlparse(url)
    netloc = parsed.netloc or parsed.path or "app"
    # Normalize host and port, e.g. localhost:3000 -> localhost_3000
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", netloc).strip("_").lower()
    return cleaned or "app"


class WorkflowSynthesizer:
    """Synthesizes structured multi-step workflow DAGs from application capability profiles."""

    def __init__(self, base_url: str = "") -> None:
        self.base_url = base_url
        self.app_scope = _compute_app_scope(base_url)
        self._synthesized_signatures: set[tuple[Any, ...]] = set()

    def synthesize_workflows(
        self,
        profile: ApplicationCapabilityProfile,
        max_workflows: int = 15,
    ) -> list[SynthesizedWorkflow]:
        """Generate deduplicated, DAG-validated workflows tailored strictly to discovered capabilities."""
        workflows: list[SynthesizedWorkflow] = []
        base = profile.base_url or self.base_url or "http://localhost/"
        app_id = profile.base_url or self.base_url or "http://localhost/"

        # -------------------------------------------------------------------
        # 1. First-Class Read-Only & Informational Workflows
        # -------------------------------------------------------------------
        if profile.has_capability(CapabilityType.CONTENT_SECTIONS, 0.60):
            wf = self._synthesize_content_hierarchy_workflow(profile, base, app_id)
            if wf:
                self._add_if_valid_and_unique(workflows, wf)

        if profile.has_capability(CapabilityType.NAVIGATION_MENU, 0.60):
            wf = self._synthesize_navigation_traversal_workflow(profile, base, app_id)
            if wf:
                self._add_if_valid_and_unique(workflows, wf)

        if profile.has_capability(CapabilityType.MEDIA_GALLERY, 0.60):
            wf = self._synthesize_media_gallery_workflow(profile, base, app_id)
            if wf:
                self._add_if_valid_and_unique(workflows, wf)

        if profile.has_capability(CapabilityType.INTERNAL_LINKS, 0.60):
            wf = self._synthesize_link_integrity_workflow(profile, base, app_id)
            if wf:
                self._add_if_valid_and_unique(workflows, wf)

        # Diagnostic runtime error budget workflow (applicable to all sites)
        wf_diag = self._synthesize_runtime_budget_workflow(profile, base, app_id)
        if wf_diag:
            self._add_if_valid_and_unique(workflows, wf_diag)

        # -------------------------------------------------------------------
        # 2. Specialized Documentation Workflows
        # -------------------------------------------------------------------
        if profile.primary_category == "documentation" or (
            profile.has_capability(CapabilityType.CONTENT_SECTIONS, 0.60)
            and profile.has_capability(CapabilityType.SEARCH_ENGINE, 0.60)
        ):
            wf_doc = self._synthesize_documentation_code_block_workflow(profile, base, app_id)
            if wf_doc:
                self._add_if_valid_and_unique(workflows, wf_doc)

        if profile.has_capability(CapabilityType.DATA_TABLES, 0.60):
            wf_table = self._synthesize_data_table_inspection_workflow(profile, base, app_id)
            if wf_table:
                self._add_if_valid_and_unique(workflows, wf_table)

        # -------------------------------------------------------------------
        # 3. Search Engine Workflow (if search discovered with confidence >= 0.60)
        # -------------------------------------------------------------------
        if profile.has_capability(CapabilityType.SEARCH_ENGINE, 0.60):
            wf_search = self._synthesize_search_workflow(profile, base, app_id)
            if wf_search:
                self._add_if_valid_and_unique(workflows, wf_search)

        # -------------------------------------------------------------------
        # 4. Form-Driven Workflows (Read-Only / Client Validation Only)
        # -------------------------------------------------------------------
        # Strict check: only generate form validation if genuine business forms exist
        if profile.has_capability(CapabilityType.INPUT_FORMS, 0.60):
            form_cap = profile.get_capability(CapabilityType.INPUT_FORMS)
            if form_cap and form_cap.attributes.get("input_count", 0) >= 1:
                wf_form = self._synthesize_form_validation_workflow(profile, base, app_id)
                if wf_form:
                    self._add_if_valid_and_unique(workflows, wf_form)

        # -------------------------------------------------------------------
        # 5. Single-Page Application (SPA) Client Routing & Widget Workflows
        # -------------------------------------------------------------------
        if profile.is_spa and profile.spa_confidence >= 0.60:
            wf_spa = self._synthesize_spa_hash_routing_workflow(profile, base, app_id)
            if wf_spa:
                self._add_if_valid_and_unique(workflows, wf_spa)

        if profile.has_capability(CapabilityType.INTERACTIVE_WIDGETS, 0.60):
            wf_widget = self._synthesize_interactive_widget_workflow(profile, base, app_id)
            if wf_widget:
                self._add_if_valid_and_unique(workflows, wf_widget)

        if profile.has_capability(CapabilityType.DASHBOARD_PANELS, 0.60):
            wf_dash = self._synthesize_dashboard_panel_workflow(profile, base, app_id)
            if wf_dash:
                self._add_if_valid_and_unique(workflows, wf_dash)

        # -------------------------------------------------------------------
        # 6. E-Commerce Workflows (Catalog Discovery & Cart Inspection Only)
        # -------------------------------------------------------------------
        # STRICT SAFETY: Never synthesize payment or purchase execution workflows.
        if profile.has_capability(CapabilityType.SHOPPING_CART, 0.60):
            wf_cart = self._synthesize_ecommerce_cart_inspection_workflow(profile, base, app_id)
            if wf_cart:
                self._add_if_valid_and_unique(workflows, wf_cart)

        # -------------------------------------------------------------------
        # 7. Authenticated Session Workflows (Strictly Evidence-Gated)
        # -------------------------------------------------------------------
        if profile.has_capability(CapabilityType.AUTHENTICATION, 0.85):
            wf_auth = self._synthesize_session_presence_workflow(profile, base, app_id)
            if wf_auth:
                self._add_if_valid_and_unique(workflows, wf_auth)

        return workflows[:max_workflows]

    # -----------------------------------------------------------------------
    # Template 1: Content Hierarchy & Structural Integrity (Informational)
    # -----------------------------------------------------------------------

    def _synthesize_content_hierarchy_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow:
        steps: dict[str, SynthesizedWorkflowStep] = {}

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Navigate to Target Application Shell",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url, description="Open base URL"),
            prerequisites=[],
            preconditions=[StepCondition(condition_type="url_matches", target=base_url)],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="body")],
            target=base_url,
            target_capability=CapabilityType.CONTENT_SECTIONS.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Observe Primary Content Landmark",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector="main, [role='main'], body", description="Observe main landmark"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="main, [role='main'], body")],
            target="main, [role='main']",
            target_capability=CapabilityType.CONTENT_SECTIONS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        steps["step_3"] = SynthesizedWorkflowStep(
            step_id="step_3",
            name="Assert Heading Structural Continuity",
            step_type=WorkflowStepType.ASSERTION.value,
            action=FunctionalAction(action="assert_visible", selector="h1, h2", description="Verify primary headings"),
            prerequisites=["step_2"],
            expected_postconditions=[StepCondition(condition_type="text_present", target="h1, h2")],
            target="h1, h2",
            target_capability=CapabilityType.CONTENT_SECTIONS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-INFO-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Primary Shell and Content Architecture Audit",
            description="Verify target application shell loads and renders semantic landmarks and heading hierarchy.",
            objective="Ensure foundational layout and heading hierarchy render cleanly without DOM corruption.",
            category="informational",
            target_capabilities=[CapabilityType.CONTENT_SECTIONS.value],
            read_only=True,
            steps=steps,
            expected_final_objective="Application shell and heading structure confirmed present and intact.",
            relevant_routes=[base_url],
            risk_level="low",
        )

    # -----------------------------------------------------------------------
    # Template 2: Multi-Tier Navigation Menu Traversal
    # -----------------------------------------------------------------------

    def _synthesize_navigation_traversal_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow:
        steps: dict[str, SynthesizedWorkflowStep] = {}
        nav_cap = profile.get_capability(CapabilityType.NAVIGATION_MENU)
        routes = list(profile.discovered_routes)

        # Ground destination in actual discovered internal route if available
        dest_url = routes[1] if len(routes) > 1 else base_url

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Access Initial Page Navigation Shell",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url),
            prerequisites=[],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="nav, [role='navigation'], .navbar")],
            target=base_url,
            target_capability=CapabilityType.NAVIGATION_MENU.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Observe Navigation Link Elements",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector="nav a, [role='navigation'] a, .navbar a"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="element_count", target="nav a, .navbar a", expected_value=1)],
            target="nav a",
            target_capability=CapabilityType.NAVIGATION_MENU.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        steps["step_3"] = SynthesizedWorkflowStep(
            step_id="step_3",
            name="Traverse Primary Navigation Route",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="nav a, [role='navigation'] a, .navbar a", description="Click navigation link"),
            prerequisites=["step_2"],
            expected_postconditions=[StepCondition(condition_type="url_matches", target=dest_url)],
            target="nav a",
            target_capability=CapabilityType.NAVIGATION_MENU.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_4"] = SynthesizedWorkflowStep(
            step_id="step_4",
            name="Assert Destination View Heading Rendered",
            step_type=WorkflowStepType.ASSERTION.value,
            action=FunctionalAction(action="assert_visible", selector="h1, h2, main"),
            prerequisites=["step_3"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="h1, h2, main")],
            target="h1, h2",
            target_capability=CapabilityType.NAVIGATION_MENU.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-NAV-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Navigation Menu Traversal and State Integrity",
            description="Verify primary navigation links transition cleanly to expected destination views.",
            objective="Confirm navigational anchors resolve to valid destination headings without broken links.",
            category="navigation",
            target_capabilities=[CapabilityType.NAVIGATION_MENU.value, CapabilityType.INTERNAL_LINKS.value],
            read_only=True,
            steps=steps,
            expected_final_objective="Navigation link successfully traversed with destination view confirmed.",
            relevant_routes=[base_url, dest_url],
            risk_level="low",
        )

    # -----------------------------------------------------------------------
    # Template 3: Media Gallery & Image Loading Audit
    # -----------------------------------------------------------------------

    def _synthesize_media_gallery_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow:
        steps: dict[str, SynthesizedWorkflowStep] = {}

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Navigate to Media Gallery Showcase",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url),
            prerequisites=[],
            target=base_url,
            target_capability=CapabilityType.MEDIA_GALLERY.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Observe Gallery and Figure Containers",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector=".gallery, figure, .portfolio-showcase"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target=".gallery, figure, img")],
            target=".gallery, figure",
            target_capability=CapabilityType.MEDIA_GALLERY.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        steps["step_3"] = SynthesizedWorkflowStep(
            step_id="step_3",
            name="Assert Image Element Rendering and Dimensions",
            step_type=WorkflowStepType.ASSERTION.value,
            action=FunctionalAction(action="assert_attribute", selector="img", attribute_name="src"),
            prerequisites=["step_2"],
            expected_postconditions=[StepCondition(condition_type="natural_image_dimensions", target="img")],
            target="img",
            target_capability=CapabilityType.MEDIA_GALLERY.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-MEDIA-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Project Showcase and Media Assets Loading Audit",
            description="Verify media gallery images, alt text, and container layouts load without rendering defects.",
            objective="Ensure gallery items have valid sources and natural display dimensions.",
            category="portfolio",
            target_capabilities=[CapabilityType.MEDIA_GALLERY.value],
            read_only=True,
            steps=steps,
            expected_final_objective="All gallery images verified loaded with valid dimensions.",
            relevant_routes=[base_url],
            risk_level="low",
        )

    # -----------------------------------------------------------------------
    # Template 4: Internal Link Integrity & Traversal
    # -----------------------------------------------------------------------

    def _synthesize_link_integrity_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow:
        steps: dict[str, SynthesizedWorkflowStep] = {}

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Navigate to Base Route",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url),
            prerequisites=[],
            target=base_url,
            target_capability=CapabilityType.INTERNAL_LINKS.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Observe Internal Same-Origin Links",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector="a[href]"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="element_count", target="a[href]", expected_value=1)],
            target="a[href]",
            target_capability=CapabilityType.INTERNAL_LINKS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        steps["step_3"] = SynthesizedWorkflowStep(
            step_id="step_3",
            name="Assert Internal Anchor Protocol Integrity",
            step_type=WorkflowStepType.ASSERTION.value,
            action=FunctionalAction(action="assert_attribute", selector="a[href]", attribute_name="href"),
            prerequisites=["step_2"],
            target="a[href]",
            target_capability=CapabilityType.INTERNAL_LINKS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-LINKS-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Internal Link Health and Anchor Verification",
            description="Inspect all same-origin anchors to verify valid href attributes and destination integrity.",
            objective="Confirm internal hyperlink integrity without navigating to unauthorized cross-origin targets.",
            category="informational",
            target_capabilities=[CapabilityType.INTERNAL_LINKS.value],
            read_only=True,
            steps=steps,
            expected_final_objective="Internal anchors validated for proper destination syntax.",
            relevant_routes=[base_url],
            risk_level="low",
        )

    # -----------------------------------------------------------------------
    # Template 5: Runtime Console and Network Budget Audit
    # -----------------------------------------------------------------------

    def _synthesize_runtime_budget_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow:
        steps: dict[str, SynthesizedWorkflowStep] = {}

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Initialize Clean Browser Session",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url),
            prerequisites=[],
            target=base_url,
            target_capability=CapabilityType.CONTENT_SECTIONS.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Observe Browser Console Error Log",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector="body"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="no_console_errors")],
            target="console",
            target_capability=CapabilityType.CONTENT_SECTIONS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        steps["step_3"] = SynthesizedWorkflowStep(
            step_id="step_3",
            name="Assert Zero Fatal HTTP Network Failures",
            step_type=WorkflowStepType.ASSERTION.value,
            action=FunctionalAction(action="assert_response", expected_status=200),
            prerequisites=["step_2"],
            expected_postconditions=[StepCondition(condition_type="no_failed_requests")],
            target="network",
            target_capability=CapabilityType.CONTENT_SECTIONS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-DIAG-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Console and Network Error Budget Audit",
            description="Verify browser console accumulates zero uncaught exceptions and zero HTTP 5xx responses.",
            objective="Ensure web runtime stability across page initialization and script execution.",
            category="informational",
            target_capabilities=[CapabilityType.CONTENT_SECTIONS.value],
            read_only=True,
            steps=steps,
            expected_final_objective="Zero console errors and zero failed resource requests verified.",
            relevant_routes=[base_url],
            risk_level="low",
        )

    # -----------------------------------------------------------------------
    # Template 6: Documentation Code Block & Hierarchy Audit
    # -----------------------------------------------------------------------

    def _synthesize_documentation_code_block_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow:
        steps: dict[str, SynthesizedWorkflowStep] = {}

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Navigate to Documentation View",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url),
            prerequisites=[],
            target=base_url,
            target_capability=CapabilityType.CONTENT_SECTIONS.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Observe Code Blocks and Syntax Containers",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector="pre, code, .highlight"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="pre, code")],
            target="pre code",
            target_capability=CapabilityType.CONTENT_SECTIONS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        steps["step_3"] = SynthesizedWorkflowStep(
            step_id="step_3",
            name="Assert Code Snippets Contain Text",
            step_type=WorkflowStepType.ASSERTION.value,
            action=FunctionalAction(action="assert_visible", selector="pre code"),
            prerequisites=["step_2"],
            expected_postconditions=[StepCondition(condition_type="text_present", target="pre code")],
            target="pre code",
            target_capability=CapabilityType.CONTENT_SECTIONS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-DOC-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Documentation Code Examples and Layout Integrity",
            description="Inspect technical documentation to verify code blocks and syntax containers render populated text.",
            objective="Confirm technical documentation renders code blocks accurately without blank containers.",
            category="documentation",
            target_capabilities=[CapabilityType.CONTENT_SECTIONS.value],
            read_only=True,
            steps=steps,
            expected_final_objective="Documentation code blocks verified populated with valid code text.",
            relevant_routes=[base_url],
            risk_level="low",
        )

    # -----------------------------------------------------------------------
    # Template 7: Data Table Inspection
    # -----------------------------------------------------------------------

    def _synthesize_data_table_inspection_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow | None:
        table_cap = profile.get_capability(CapabilityType.DATA_TABLES)
        if not table_cap or table_cap.attributes.get("table_count", 0) < 1:
            return None  # Grounded: Suppress if no tables exist

        steps: dict[str, SynthesizedWorkflowStep] = {}

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Navigate to Data Grid View",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url),
            prerequisites=[],
            target=base_url,
            target_capability=CapabilityType.DATA_TABLES.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Observe Table Structure and Columns",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector="table, [role='grid']"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="th, [role='columnheader']")],
            target="table th",
            target_capability=CapabilityType.DATA_TABLES.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        steps["step_3"] = SynthesizedWorkflowStep(
            step_id="step_3",
            name="Assert Table Contains Data Rows",
            step_type=WorkflowStepType.ASSERTION.value,
            action=FunctionalAction(action="assert_visible", selector="table tbody tr, [role='row']"),
            prerequisites=["step_2"],
            expected_postconditions=[StepCondition(condition_type="element_count", target="table tr", expected_value=2)],
            target="table tr",
            target_capability=CapabilityType.DATA_TABLES.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-TABLE-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Structured Data Table and Grid Audit",
            description="Verify data tables contain headers and populated data rows without rendering anomalies.",
            objective="Ensure data grids and tables render populated rows and consistent column headers.",
            category="informational",
            target_capabilities=[CapabilityType.DATA_TABLES.value],
            read_only=True,
            steps=steps,
            expected_final_objective="Table headers and data rows verified populated.",
            relevant_routes=[base_url],
            risk_level="low",
        )

    # -----------------------------------------------------------------------
    # Template 8: Search Engine Query Workflow (Side-Effect Evaluated)
    # -----------------------------------------------------------------------

    def _synthesize_search_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow | None:
        search_cap = profile.get_capability(CapabilityType.SEARCH_ENGINE)
        if not search_cap:
            return None

        sel = search_cap.attributes.get("search_selector")
        if not sel:
            return None  # Grounded: Suppress if no search selector was discovered

        search_selector = f"#{sel}" if not sel.startswith(("#", ".", "[")) else sel
        method = search_cap.attributes.get("method", "get").lower()
        has_safe_policy = bool(search_cap.attributes.get("safe_policy", False))

        # Side-effect evaluation:
        # Observing GET alone does NOT establish confirmed read-only status in modern web applications.
        # Differentiate between established safe policies (CONFIRMED_READ_ONLY),
        # unverified GET observations (OBSERVED_GET_ONLY), and POST/mutative queries (UNCERTAIN_INTERACTION).
        if has_safe_policy:
            submit_side_effect = SideEffectClassification.READ_ONLY_QUERY.value
            assurance = ReadOnlyAssurance.CONFIRMED_READ_ONLY.value
            is_read_only = True
            risk_lvl = "low"
        elif method == "get":
            submit_side_effect = SideEffectClassification.UNCERTAIN_INTERACTION.value
            assurance = ReadOnlyAssurance.OBSERVED_GET_ONLY.value
            is_read_only = False
            risk_lvl = "medium"
        else:
            submit_side_effect = SideEffectClassification.UNCERTAIN_INTERACTION.value
            assurance = ReadOnlyAssurance.UNCERTAIN_INTERACTION.value
            is_read_only = False
            risk_lvl = "medium"

        steps: dict[str, SynthesizedWorkflowStep] = {}

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Access View with Search Capability",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url),
            prerequisites=[],
            target=base_url,
            target_capability=CapabilityType.SEARCH_ENGINE.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Enter Read-Only Search Query",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="fill", selector=search_selector, value="test query", description="Fill search query"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target=search_selector)],
            target=search_selector,
            target_capability=CapabilityType.SEARCH_ENGINE.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.EPHEMERAL_UI.value,
        )

        steps["step_3"] = SynthesizedWorkflowStep(
            step_id="step_3",
            name="Submit Search Query",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="submit", selector=f"form:has({search_selector}), button[type='submit']", optional=True),
            prerequisites=["step_2"],
            target="button[type='submit']",
            target_capability=CapabilityType.SEARCH_ENGINE.value,
            requires_state_transition=True,
            side_effect=submit_side_effect,
            read_only_assurance=assurance,
        )

        steps["step_4"] = SynthesizedWorkflowStep(
            step_id="step_4",
            name="Observe Search Result Container",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector="main, .results, .search-results, body"),
            prerequisites=["step_3"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="main, body")],
            target="main",
            target_capability=CapabilityType.SEARCH_ENGINE.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-SEARCH-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Search Engine Query Resolution Flow",
            description="Dispatch search query and observe search result container response.",
            objective="Confirm search engine input processes queries and updates destination view.",
            category="search",
            target_capabilities=[CapabilityType.SEARCH_ENGINE.value],
            read_only=is_read_only,
            read_only_assurance=assurance,
            steps=steps,
            expected_final_objective="Search query executed with results container observed.",
            relevant_routes=[base_url],
            risk_level=risk_lvl,
        )

    # -----------------------------------------------------------------------
    # Template 9: Safe Form Validation Workflow (Without Real Submission)
    # -----------------------------------------------------------------------

    def _synthesize_form_validation_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow | None:
        form_cap = profile.get_capability(CapabilityType.INPUT_FORMS)
        if not form_cap:
            return None

        fields = form_cap.attributes.get("fields", [])
        # Grounded selector: target the first actual discovered field
        first_field = fields[0] if fields else "input:not([type='hidden'])"
        field_selector = f"[name='{first_field}']" if first_field and not first_field.startswith(("[", "#", ".")) else first_field

        steps: dict[str, SynthesizedWorkflowStep] = {}

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Navigate to Form View",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url),
            prerequisites=[],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="form, input")],
            target=base_url,
            target_capability=CapabilityType.INPUT_FORMS.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Observe Required Field Attributes and Controls",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector="form, label, input[required]"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="form")],
            target="form",
            target_capability=CapabilityType.INPUT_FORMS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        # Step 3: Trigger client-side validation check WITHOUT submitting to real backend
        steps["step_3"] = SynthesizedWorkflowStep(
            step_id="step_3",
            name="Trigger Client-Side Input Focus and Blur",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector=field_selector, optional=True, description="Focus input control"),
            prerequisites=["step_2"],
            target=field_selector,
            target_capability=CapabilityType.INPUT_FORMS.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.EPHEMERAL_UI.value,  # Ephemeral UI interaction
        )

        steps["step_4"] = SynthesizedWorkflowStep(
            step_id="step_4",
            name="Assert Form Structure Remains Stable",
            step_type=WorkflowStepType.ASSERTION.value,
            action=FunctionalAction(action="assert_visible", selector="form"),
            prerequisites=["step_3"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="form")],
            target="form",
            target_capability=CapabilityType.INPUT_FORMS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-FORM-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Safe Form Field Structure and Client Validation Audit",
            description="Inspect input fields, labels, and required attributes without submitting data to backend endpoints.",
            objective="Ensure input forms render accessible labels and required validation attributes.",
            category="form_driven",
            target_capabilities=[CapabilityType.INPUT_FORMS.value],
            read_only=True,
            steps=steps,
            expected_final_objective="Form field structure and client-side validation attributes verified.",
            relevant_routes=[base_url],
            risk_level="low",
        )

    # -----------------------------------------------------------------------
    # Template 10: Single-Page Application (SPA) Hash Routing Workflow
    # -----------------------------------------------------------------------

    def _synthesize_spa_hash_routing_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow | None:
        # SPA routing requires concrete evidence of hash routing or router links
        has_hash_route = any("#/" in r for r in (profile.discovered_routes + [base_url]))
        has_hash_indicator = any("hash" in str(ind).lower() for ind in profile.spa_indicators)
        if not (has_hash_route or has_hash_indicator):
            return None  # Grounded: Suppress if no hash-routing evidence exists

        target_hash = next((r for r in profile.discovered_routes if "#/" in r), "#/view")

        steps: dict[str, SynthesizedWorkflowStep] = {}

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Initialize SPA Client Shell",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url),
            prerequisites=[],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="#root, #app, [data-reactroot], app-root")],
            target=base_url,
            target_capability=CapabilityType.NAVIGATION_MENU.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Observe SPA Client Router Links",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector="a[href*='#/'], .router-link"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="element_count", target="a[href*='#/']", expected_value=1)],
            target="a[href*='#/']",
            target_capability=CapabilityType.NAVIGATION_MENU.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        steps["step_3"] = SynthesizedWorkflowStep(
            step_id="step_3",
            name="Dispatch Client-Side Route Transition",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="a[href*='#/'], .router-link", description="Click SPA hash link"),
            prerequisites=["step_2"],
            expected_postconditions=[StepCondition(condition_type="url_matches", target=target_hash)],
            target="a[href*='#/']",
            target_capability=CapabilityType.NAVIGATION_MENU.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_4"] = SynthesizedWorkflowStep(
            step_id="step_4",
            name="Assert SPA Dynamic Viewport Rendered Without Full Reload",
            step_type=WorkflowStepType.ASSERTION.value,
            action=FunctionalAction(action="assert_visible", selector="main, .spa-viewport, [role='main']"),
            prerequisites=["step_3"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="main, .spa-viewport")],
            target="main",
            target_capability=CapabilityType.NAVIGATION_MENU.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-SPA-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Single-Page Application Client Route Transition",
            description="Verify client-side hash routing updates the DOM viewport without unhandled page crashes.",
            objective="Confirm SPA framework executes client-side navigation seamlessly.",
            category="web_application",
            target_capabilities=[CapabilityType.NAVIGATION_MENU.value],
            read_only=True,
            steps=steps,
            expected_final_objective="SPA route transition executed with updated viewport verified.",
            relevant_routes=[base_url, target_hash],
            risk_level="low",
        )

    # -----------------------------------------------------------------------
    # Template 11: Interactive Widgets (Tabs & Dialogs)
    # -----------------------------------------------------------------------

    def _synthesize_interactive_widget_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow:
        steps: dict[str, SynthesizedWorkflowStep] = {}

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Navigate to Interactive View",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url),
            prerequisites=[],
            target=base_url,
            target_capability=CapabilityType.INTERACTIVE_WIDGETS.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Observe Tabbed Controls and Roles",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector="[role='tablist'], [role='tab'], .tab-bar"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="[role='tab']")],
            target="[role='tab']",
            target_capability=CapabilityType.INTERACTIVE_WIDGETS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        steps["step_3"] = SynthesizedWorkflowStep(
            step_id="step_3",
            name="Switch Active Tab Control",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="[role='tab']:not([aria-selected='true'])", optional=True, description="Click alternate tab"),
            prerequisites=["step_2"],
            target="[role='tab']",
            target_capability=CapabilityType.INTERACTIVE_WIDGETS.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.EPHEMERAL_UI.value,  # Tab switching is Ephemeral UI
        )

        steps["step_4"] = SynthesizedWorkflowStep(
            step_id="step_4",
            name="Assert Tabpanel Container Visibility",
            step_type=WorkflowStepType.ASSERTION.value,
            action=FunctionalAction(action="assert_visible", selector="[role='tabpanel'], .tab-content"),
            prerequisites=["step_3"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target="[role='tabpanel'], .tab-content")],
            target="[role='tabpanel']",
            target_capability=CapabilityType.INTERACTIVE_WIDGETS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-WIDGET-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Interactive Tab Widget State Switching",
            description="Verify ARIA tab controls toggle active state and reveal corresponding tabpanel content.",
            objective="Ensure interactive tab widgets update state and display linked tabpanels.",
            category="web_application",
            target_capabilities=[CapabilityType.INTERACTIVE_WIDGETS.value],
            read_only=True,
            steps=steps,
            expected_final_objective="Tab state switch verified with visible tabpanel content.",
            relevant_routes=[base_url],
            risk_level="low",
        )

    # -----------------------------------------------------------------------
    # Template 12: Dashboard Panels & Metrics
    # -----------------------------------------------------------------------

    def _synthesize_dashboard_panel_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow:
        steps: dict[str, SynthesizedWorkflowStep] = {}

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Navigate to Telemetry Dashboard",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url),
            prerequisites=[],
            target=base_url,
            target_capability=CapabilityType.DASHBOARD_PANELS.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Observe Metric Panels and Cards",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector=".metric-card, .card, .metrics-grid"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target=".metric-card, .card")],
            target=".metric-card",
            target_capability=CapabilityType.DASHBOARD_PANELS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        steps["step_3"] = SynthesizedWorkflowStep(
            step_id="step_3",
            name="Assert Telemetry Values Non-Empty",
            step_type=WorkflowStepType.ASSERTION.value,
            action=FunctionalAction(action="assert_visible", selector=".metric-value, .card-body"),
            prerequisites=["step_2"],
            expected_postconditions=[StepCondition(condition_type="text_present", target=".metric-value, .card-body")],
            target=".metric-value",
            target_capability=CapabilityType.DASHBOARD_PANELS.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-DASH-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Telemetry Dashboard Metric Panels Inspection",
            description="Verify telemetry dashboard cards and metrics render populated values.",
            objective="Ensure telemetry dashboard metrics render with non-empty values.",
            category="web_application",
            target_capabilities=[CapabilityType.DASHBOARD_PANELS.value],
            read_only=True,
            steps=steps,
            expected_final_objective="Dashboard telemetry panels verified populated.",
            relevant_routes=[base_url],
            risk_level="low",
        )

    # -----------------------------------------------------------------------
    # Template 13: E-Commerce Product Discovery & Cart Inspection
    # -----------------------------------------------------------------------

    def _synthesize_ecommerce_cart_inspection_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow:
        cart_cap = profile.get_capability(CapabilityType.SHOPPING_CART)
        cart_routes = cart_cap.attributes.get("cart_routes", []) if cart_cap else []
        cart_target = cart_routes[0] if cart_routes else "a[href*='cart'], .cart-link"

        steps: dict[str, SynthesizedWorkflowStep] = {}

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Navigate to Store Catalog",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url),
            prerequisites=[],
            target=base_url,
            target_capability=CapabilityType.SHOPPING_CART.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Observe Product Catalog and Cart Badge",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector=".product-card, .cart-badge, .cart-link"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target=".product-card, .cart-badge")],
            target=".product-card",
            target_capability=CapabilityType.SHOPPING_CART.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        steps["step_3"] = SynthesizedWorkflowStep(
            step_id="step_3",
            name="Navigate to Shopping Cart View",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector="a[href*='cart'], .cart-link, #cart-drawer", description="Inspect cart"),
            prerequisites=["step_2"],
            target="a[href*='cart']",
            target_capability=CapabilityType.SHOPPING_CART.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_4"] = SynthesizedWorkflowStep(
            step_id="step_4",
            name="Assert Shopping Basket State Consistency",
            step_type=WorkflowStepType.ASSERTION.value,
            action=FunctionalAction(action="assert_visible", selector=".cart-items, .cart-subtotal, .cart-drawer"),
            prerequisites=["step_3"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target=".cart-subtotal, .cart-items")],
            target=".cart-items",
            target_capability=CapabilityType.SHOPPING_CART.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-ECOM-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Product Catalog and Shopping Basket Inspection",
            description="Inspect product cards and verify shopping basket renders state consistently without financial transactions.",
            objective="Ensure product catalog and shopping cart state display accurately without executing purchases.",
            category="e_commerce",
            target_capabilities=[CapabilityType.SHOPPING_CART.value],
            read_only=True,
            steps=steps,
            expected_final_objective="Product cards and shopping basket verified intact without payment execution.",
            relevant_routes=[base_url, cart_target],
            risk_level="low",
        )

    # -----------------------------------------------------------------------
    # Template 14: Authenticated Session Presence (Strictly Evidence-Gated)
    # -----------------------------------------------------------------------

    def _synthesize_session_presence_workflow(
        self, profile: ApplicationCapabilityProfile, base_url: str, app_id: str
    ) -> SynthesizedWorkflow:
        steps: dict[str, SynthesizedWorkflowStep] = {}

        steps["step_1"] = SynthesizedWorkflowStep(
            step_id="step_1",
            name="Navigate to Application Origin",
            step_type=WorkflowStepType.NAVIGATION.value,
            action=FunctionalAction(action="navigate", selector=base_url),
            prerequisites=[],
            target=base_url,
            target_capability=CapabilityType.AUTHENTICATION.value,
            requires_state_transition=True,
            side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        )

        steps["step_2"] = SynthesizedWorkflowStep(
            step_id="step_2",
            name="Observe Authentication Identity or Controls",
            step_type=WorkflowStepType.OBSERVATION.value,
            action=FunctionalAction(action="record_text", selector=".user-session-card, #btn-logout, a[href*='login']"),
            prerequisites=["step_1"],
            expected_postconditions=[StepCondition(condition_type="element_visible", target=".user-session-card, #btn-logout, a[href*='login']")],
            target="auth_controls",
            target_capability=CapabilityType.AUTHENTICATION.value,
            requires_state_transition=False,
            side_effect=SideEffectClassification.NO_INTERACTION.value,
        )

        template_id = "WF-AUTH-001"
        wf_id = f"{self.app_scope}:{template_id}"
        return SynthesizedWorkflow(
            workflow_id=wf_id,
            template_id=template_id,
            app_identity=app_id,
            name="Authentication Session Controls Inspection",
            description="Verify presence of active authentication indicators or sign-in controls.",
            objective="Confirm authentication session indicators render accurately.",
            category="web_application",
            target_capabilities=[CapabilityType.AUTHENTICATION.value],
            read_only=True,
            steps=steps,
            expected_final_objective="Authentication controls observed.",
            relevant_routes=[base_url],
            risk_level="low",
        )

    # -----------------------------------------------------------------------
    # Deduplication & DAG Validation Gate
    # -----------------------------------------------------------------------

    def _add_if_valid_and_unique(
        self,
        collection: list[SynthesizedWorkflow],
        workflow: SynthesizedWorkflow,
    ) -> bool:
        """Validate DAG invariants and deduplicate using rich semantic signature."""
        # 1. Validate DAG
        valid, err = workflow.validate_dag()
        if not valid:
            return False

        # 2. Build comprehensive semantic signature:
        # - Target application identity (app_identity)
        # - Objective (normalized)
        # - Expected final objective (normalized)
        # - Category (normalized)
        # - Target capabilities (sorted tuple)
        # - Relevant routes (sorted tuple)
        # - Workflow read_only_assurance
        # - Per-step structural invariants & expectations (sorted by step_id):
        #   (step_id, step_type, action_type, normalized by, normalized selector,
        #    redacted action value, redacted action expected, redacted action description,
        #    action attribute_name, action expected_status, action optional,
        #    sorted prerequisites, sorted alternative_step_ids,
        #    requires_state_transition, requires_auth,
        #    preconditions with target/expected_value,
        #    postconditions with target/expected_value,
        #    side_effect, read_only_assurance)
        step_signatures = []
        for sid in sorted(workflow.steps.keys()):
            s = workflow.steps[sid]
            action_type = s.action.action if s.action else "none"
            norm_by = s.action.by.strip().lower() if s.action and s.action.by else "css"
            norm_sel = re.sub(r"\s+", " ", (s.action.selector if s.action else "").strip().lower())

            raw_val = str(s.action.value) if s.action and s.action.value is not None else ""
            is_sensitive_step = (
                "password" in norm_sel
                or "secret" in norm_sel
                or "token" in norm_sel
                or "password" in s.target.lower()
                or "secret" in s.target.lower()
            )

            if is_sensitive_step:
                act_val = "[REDACTED]"
            else:
                act_val = redact_text(raw_val).strip()

            raw_exp = str(s.action.expected) if s.action and s.action.expected is not None else ""
            if is_sensitive_step:
                act_exp = "[REDACTED]" if raw_exp else ""
            else:
                act_exp = redact_text(raw_exp).strip()

            raw_desc = str(s.action.description) if s.action and s.action.description is not None else ""
            if is_sensitive_step and raw_val:
                raw_desc = raw_desc.replace(raw_val, "[REDACTED]")
            act_desc = re.sub(r"\s+", " ", redact_text(raw_desc).strip().lower())

            act_attr = (s.action.attribute_name or "").strip().lower() if s.action else ""
            act_status = s.action.expected_status if s.action and s.action.expected_status else 200
            act_optional = bool(s.action.optional) if s.action else False

            prereqs = tuple(sorted(s.prerequisites))
            alts = tuple(sorted(s.alternative_step_ids))

            pre_conds = tuple(sorted(
                (
                    c.condition_type,
                    re.sub(r"\s+", " ", c.target.strip().lower()),
                    "[REDACTED]" if any(k in c.target.lower() for k in ("password", "secret", "token")) else redact_text(str(c.expected_value)).strip(),
                )
                for c in s.preconditions
            ))

            post_conds = tuple(sorted(
                (
                    c.condition_type,
                    re.sub(r"\s+", " ", c.target.strip().lower()),
                    "[REDACTED]" if any(k in c.target.lower() for k in ("password", "secret", "token")) else redact_text(str(c.expected_value)).strip(),
                )
                for c in s.expected_postconditions
            ))

            step_signatures.append((
                sid,
                s.step_type,
                action_type,
                norm_by,
                norm_sel,
                act_val,
                act_exp,
                act_desc,
                act_attr,
                act_status,
                act_optional,
                prereqs,
                alts,
                s.requires_state_transition,
                s.requires_auth,
                pre_conds,
                post_conds,
                s.side_effect,
                s.read_only_assurance,
            ))

        sig = (
            workflow.app_identity.strip().lower(),
            re.sub(r"\s+", " ", workflow.objective.strip().lower()),
            re.sub(r"\s+", " ", workflow.expected_final_objective.strip().lower()),
            workflow.category.strip().lower(),
            tuple(sorted(workflow.target_capabilities)),
            tuple(sorted(workflow.relevant_routes)),
            workflow.read_only_assurance,
            tuple(step_signatures),
        )

        if sig in self._synthesized_signatures:
            return False

        self._synthesized_signatures.add(sig)
        collection.append(workflow)
        return True
