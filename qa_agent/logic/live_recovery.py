"""The five recovery strategies, decided from the live page instead of a stored profile.

They keep the identity, risk level and ranking of the strategies they extend and plug into the
same registry, so the orchestrator treats them like any other. What changes is the evidence: each
one needs a fact from :class:`RecoveryAnalyzer`, and each keeps the original expected results, so
a recovery only counts when the original objective is met.

Two rules hold for all of them. An action that was carried out is never carried out again, except
loading a page. And the step under test is never replaced by an easier one: only steps that bring
the application into position may be reached another way.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from qa_agent.core.models import (
    AdaptiveExecutionBudget,
    AdaptivePlanningBudget,
    ApplicationCapabilityProfile,
    DeviationType,
    FunctionalAction,
    ReadOnlyAssurance,
    SideEffectClassification,
    StateDeviationReport,
    StrategyApplicability,
    StrategyExecutionAttempt,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowRevision,
    WorkflowStepExecutionRecord,
    WorkflowStepType,
)
from qa_agent.core.site_models import RecoveryAnalysis
from qa_agent.logic.multi_strategy_orchestrator import (
    AlternativeNavigationStrategy,
    AlternativeStepFallbackStrategy,
    DynamicSettlingStrategy,
    ModalDismissalStrategy,
    SelectorSubstitutionStrategy,
    StrategyRegistry,
)
from qa_agent.logic.overlay_policy import select_dismissal
from qa_agent.logic.recovery_analysis import RecoveryAnalyzer
from qa_agent.logic.scenario_workflow import SETUP

_CONFIRMED = ReadOnlyAssurance.CONFIRMED_READ_ONLY.value
_REPEATABLE_EFFECTS = {SideEffectClassification.EPHEMERAL_UI.value, SideEffectClassification.READ_ONLY_QUERY.value, SideEffectClassification.LOCATION_CHANGE.value}


class _LiveStrategy:
    """Shared plumbing; mixed into the existing strategy classes."""

    strategy_id: str
    risk_level: str
    estimated_cost: int
    supported_deviations = {d.value for d in DeviationType}

    def __init__(self, analyzer: RecoveryAnalyzer) -> None:
        self.analyzer = analyzer

    # Subclasses return (reason, confidence) when applicable or a plain reason when not.
    def decide(self, step: SynthesizedWorkflowStep, analysis: RecoveryAnalysis, workflow: SynthesizedWorkflow, tried: int, executed: set[str]) -> tuple[str, float] | str:
        raise NotImplementedError

    def revise(self, workflow: SynthesizedWorkflow, step: SynthesizedWorkflowStep, analysis: RecoveryAnalysis, budget: AdaptivePlanningBudget) -> dict[str, Any]:
        raise NotImplementedError

    def check_applicability(
        self, original_workflow: SynthesizedWorkflow, deviation_report: StateDeviationReport, capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord], remaining_budget: AdaptiveExecutionBudget, history: list[StrategyExecutionAttempt],
    ) -> StrategyApplicability:
        step, analysis = original_workflow.steps.get(deviation_report.step_id), self.analyzer.last
        if step is None or step.action is None or analysis is None:
            verdict: tuple[str, float] | str = "The failed step has no action or the page could not be analysed."
        else:
            tried = sum(1 for h in history if h.strategy_id == self.strategy_id)
            verdict = self.decide(step, analysis, original_workflow, tried, {r.step_id for r in execution_evidence})
        if isinstance(verdict, str):
            return StrategyApplicability(strategy_id=self.strategy_id, is_applicable=False, reason=verdict)
        reason, confidence = verdict
        return StrategyApplicability(
            strategy_id=self.strategy_id, is_applicable=True, confidence=confidence, expected_benefit=0.85, risk_level=self.risk_level,
            estimated_cost=self.estimated_cost, reason=reason, required_evidence=[analysis.failure_kind],
        )

    def generate_candidate(
        self, planner: Any, original_workflow: SynthesizedWorkflow, deviation_report: StateDeviationReport, capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord], planning_budget: AdaptivePlanningBudget, parent_rev_id: str | None, rev_num: int,
    ) -> WorkflowRevision:
        revised = SynthesizedWorkflow.from_dict(original_workflow.to_dict())
        step = revised.steps[deviation_report.step_id]
        planning_budget.record_step_retry(step.step_id)
        details = self.revise(revised, step, self.analyzer.last, planning_budget)
        valid, reason = revised.validate_dag()
        return WorkflowRevision(
            revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_{self.strategy_id}", workflow_id=original_workflow.workflow_id, parent_revision_id=parent_rev_id,
            revision_number=rev_num, modified_step_ids=[step.step_id], inserted_step_ids=details.get("inserted", []), removed_step_ids=[],
            strategy_applied=self.strategy_id, rationale=details["rationale"], supporting_evidence=[self.analyzer.last.why],
            evidence_fingerprint=deviation_report.evidence_fingerprint, revised_workflow=revised if valid else None,
            validation_status="valid" if valid else "rejected", rejection_reasons=[] if valid else [reason],
        )


def _insert_before(workflow: SynthesizedWorkflow, step: SynthesizedWorkflowStep, new_id: str, name: str, action: FunctionalAction, step_type: str, effect: str) -> str:
    while new_id in workflow.steps:
        new_id += "_again"
    workflow.steps[new_id] = SynthesizedWorkflowStep(
        new_id, name, step_type, action, prerequisites=list(step.prerequisites), side_effect=effect, read_only_assurance=_CONFIRMED,
        requires_state_transition=False, target_capability="recovery",
    )
    step.prerequisites = [new_id]
    return new_id


class LiveSettling(_LiveStrategy, DynamicSettlingStrategy):
    """Give the page the time it demonstrably needs, without repeating anything."""

    def decide(self, step, analysis, workflow, tried, executed):
        if tried:
            return "Waiting was already tried."
        if analysis.objective_already_met:
            return "The expected result is there now; only the check came too early.", 0.98
        if analysis.failure_kind == "late_element":
            return "The element has appeared since, and the action was never carried out.", 0.95
        if analysis.failure_kind == "navigation_error":
            return "The page did not load because of a network problem; loading it again is safe.", 0.7
        if not analysis.page_state.get("settled", True) and analysis.failure_kind in ("element_missing", "no_effect"):
            return "The page is still loading.", 0.7
        return "The page is idle, so waiting cannot change the outcome."

    def revise(self, workflow, step, analysis, budget):
        if analysis.safe_to_retry:
            new = _insert_before(workflow, step, f"wait_{step.step_id}", "Wait for the page to settle", FunctionalAction("settle", timeout_ms=5000), WorkflowStepType.OBSERVATION.value, SideEffectClassification.NO_INTERACTION.value)
            return {"rationale": f"Waited for the page, then carried out \"{step.name}\". {analysis.retry_reason}", "inserted": [new]}
        # The action already happened: observe its result again, with the original expectations.
        step.action = FunctionalAction("settle", timeout_ms=6000)
        step.step_type, step.side_effect, step.read_only_assurance = WorkflowStepType.OBSERVATION.value, SideEffectClassification.NO_INTERACTION.value, _CONFIRMED
        step.preconditions, step.alternative_step_ids = [], []
        return {"rationale": f"Observed the result of \"{step.name}\" again without repeating the action."}


class LiveSubstitution(_LiveStrategy, SelectorSubstitutionStrategy):
    """Use the one control on the page that is clearly the same as the missing one."""

    def decide(self, step, analysis, workflow, tried, executed):
        if analysis.failure_kind != "element_missing":
            return "The element is not missing; a hidden, disabled or covered control must not be bypassed."
        if not analysis.equivalent_elements:
            return "No element on the page is clearly the same control."
        best = analysis.equivalent_elements[0]
        return f"\"{best['name']}\" matches the missing control with a similarity of {best['score']:.2f}.", float(best["score"])

    def revise(self, workflow, step, analysis, budget):
        best = analysis.equivalent_elements[0]
        old = self.analyzer.registry.lookup(step.action.selector)
        stale = {c.selector for c in old.locators} if old else {step.action.selector}
        new_element = best["element"]
        for candidate in new_element.locators:
            self.analyzer.registry.bind(candidate.selector, new_element)
        for item in workflow.steps.values():
            if item.action and item.action.selector in stale:
                item.action.selector = best["selector"]
            for condition in [*item.preconditions, *item.expected_postconditions]:
                if condition.target in stale:
                    condition.target = best["selector"]
        return {"rationale": f"\"{best['name']}\" replaces the control that was described earlier (similarity {best['score']:.2f})."}


class LiveOverlayDismissal(_LiveStrategy, ModalDismissalStrategy):
    """Close what covers the element, but only with a control that means nothing except "close"."""

    def decide(self, step, analysis, workflow, tried, executed):
        overlay = self.analyzer.overlay
        if analysis.failure_kind != "obscured":
            return "Nothing covers the element."
        if overlay is None:
            return "The element is covered by something that is not a dismissible overlay."
        if tried >= 2:
            return "Two overlays were already closed for this scenario."
        control = select_dismissal(overlay.controls)
        if control:
            return f"\"{overlay.title or 'The overlay'}\" can be closed with \"{control.get('text') or control.get('aria_label')}\".", 0.92
        if overlay.modal:
            return "The dialog has no clear close control; the Escape key is its standard way out.", 0.7
        return "The overlay offers no control that only closes it."

    def revise(self, workflow, step, analysis, budget):
        overlay = self.analyzer.overlay
        control = select_dismissal(overlay.controls)
        budget.record_modal_dismissal_proposal()
        action = FunctionalAction("click", control["selector"], timeout_ms=3000) if control else FunctionalAction("press", "Escape", timeout_ms=1500)
        how = f"\"{control.get('text') or control.get('aria_label')}\"" if control else "the Escape key"
        new = _insert_before(workflow, step, f"dismiss_{step.step_id}", f"Close \"{overlay.title or 'overlay'}\" with {how}", action, WorkflowStepType.ACTION.value, SideEffectClassification.EPHEMERAL_UI.value)
        return {"rationale": f"Closed \"{overlay.title or 'the overlay'}\" with {how}, then carried out \"{step.name}\".", "inserted": [new]}


class LiveNavigation(_LiveStrategy, AlternativeNavigationStrategy):
    """Reach the same page another way. Never used when the way itself is under test."""

    def decide(self, step, analysis, workflow, tried, executed):
        if step.target_capability != SETUP:
            return "How the page is reached is part of this test, so another way would not prove the same."
        if tried:
            return "Another way was already tried."
        if not analysis.safe_to_retry or not analysis.equivalent_routes:
            return "No other way to the same destination was observed."
        if analysis.failure_kind == "element_missing" and analysis.equivalent_elements:
            return "The link still exists under another description."
        route = analysis.equivalent_routes[0]
        return (f"The destination is known: {route['url']}." if route["kind"] == "direct" else f"{route['url']} links to the same page."), 0.8

    def revise(self, workflow, step, analysis, budget):
        route = analysis.equivalent_routes[0]
        if route["kind"] == "direct":
            step.action, step.step_type = FunctionalAction("navigate", route["url"], timeout_ms=20000), WorkflowStepType.NAVIGATION.value
            step.side_effect, step.read_only_assurance = SideEffectClassification.LOCATION_CHANGE.value, _CONFIRMED
            return {"rationale": f"Opened {route['url']} directly because the link to it was missing."}
        new = _insert_before(workflow, step, f"via_{step.step_id}", f"Open {route['url']}", FunctionalAction("navigate", route["url"], timeout_ms=20000), WorkflowStepType.NAVIGATION.value, SideEffectClassification.LOCATION_CHANGE.value)
        step.action, step.step_type = FunctionalAction("click", route["selector"], timeout_ms=5000), WorkflowStepType.ACTION.value
        return {"rationale": f"Reached the page through the link \"{route['name']}\" on {route['url']}.", "inserted": [new]}


class LiveAlternativeStep(_LiveStrategy, AlternativeStepFallbackStrategy):
    """Use the second way of doing the same thing that the scenario itself defines."""

    def decide(self, step, analysis, workflow, tried, executed):
        available = [s for s in step.alternative_step_ids if s in workflow.steps and s not in executed]
        if not available:
            return "The scenario defines no other way for this step."
        if not analysis.safe_to_retry and step.side_effect not in _REPEATABLE_EFFECTS:
            return "The action may have changed data; doing it another way could apply it twice."
        if analysis.failure_kind in ("server_error", "session_lost", "obscured") or analysis.objective_already_met:
            return "Another way to do the same would meet the same obstacle."
        return f"\"{workflow.steps[available[0]].name}\" serves the same purpose.", 0.75

    generate_candidate = AlternativeStepFallbackStrategy.generate_candidate


def live_strategy_registry(analyzer: RecoveryAnalyzer) -> StrategyRegistry:
    """The standard registry with every strategy replaced by its evidence-based version."""
    registry = StrategyRegistry()
    factories: list[Callable[[RecoveryAnalyzer], Any]] = [LiveSettling, LiveSubstitution, LiveOverlayDismissal, LiveNavigation, LiveAlternativeStep]
    for factory in factories:
        registry.register(factory(analyzer))
    return registry
