"""Multi-Strategy Orchestration & Adaptive Workflow Intelligence (Phase 7.3.5.5).

Coordinates adaptive recovery strategies available across the system:
- Dynamic settling
- Selector substitution
- Ephemeral modal dismissal
- Alternative navigation
- Alternative step fallback

Enforces:
1. Strategy Registry: formal applicability checks, required evidence, risk classification.
2. Deterministic Ranking: multi-factor ranking based on benefit, confidence, risk, cost, and history.
3. Sequential Execution: Option A sub-DAG execution, candidate safety validation before adoption.
4. Fallback Support: If strategy #1 is rejected or produces a safe non-successful outcome,
   seamlessly falls back to strategy #2.
5. Global Budget Enforcement: All strategies share the same AdaptiveExecutionBudget; counters
   are never reset.
6. Fail-Closed Safety: Preserves all WorkflowRuntimeSafetyGate rules, lock lease fencing,
   and quarantined recovery states.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import time
from abc import ABC, abstractmethod
from typing import Any, Callable
from uuid import uuid4

from qa_agent.core.database import (
    acquire_execution_lock,
    get_adaptive_execution_state,
    release_execution_lock,
    renew_execution_lock,
    save_adaptive_execution_state,
    save_revision_and_decision,
    save_workflow_orchestration,
    save_workflow_replanning_decision,
    save_workflow_revision,
    verify_execution_lock,
)
from qa_agent.core.models import (
    AdaptiveExecutionBudget,
    AdaptiveExecutionReport,
    AdaptiveExecutionState,
    AdaptivePlanningBudget,
    ApplicationCapabilityProfile,
    CandidateRanking,
    Credentials,
    DeviationSeverity,
    DeviationType,
    FunctionalAction,
    ModalControl,
    ModalObservation,
    OrchestrationStatus,
    ReadOnlyAssurance,
    RecoveryStatus,
    ReplanningStrategy,
    SideEffectClassification,
    StateDeviationReport,
    StrategyApplicability,
    StrategyExecutionAttempt,
    StrategyRiskLevel,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowExecutionOutcome,
    WorkflowExecutionReport,
    WorkflowOrchestrationRecord,
    WorkflowReplanningDecision,
    WorkflowRevision,
    WorkflowStepExecutionRecord,
    WorkflowStepOutcome,
    WorkflowStepType,
)
from qa_agent.logic.adaptive_workflow_planner import (
    AMBIGUOUS_MODAL_KEYWORDS,
    AdaptiveWorkflowPlanner,
    compute_candidate_fingerprint,
)
from qa_agent.logic import observable_conditions
from qa_agent.logic.recovery_analysis import describe_analysis
from qa_agent.logic.runtime_state_assessment import RuntimeStateAssessment
from qa_agent.logic.safety import is_workflow_mutation_authorized, same_origin
from qa_agent.logic.workflow_execution_engine import (
    DAGScheduler,
    WorkflowExecutionEngine,
    WorkflowRuntimeSafetyGate,
)

logger = logging.getLogger(__name__)


# ===========================================================================
# 1. Strategy Identification & Base Strategy Abstraction
# ===========================================================================

class StrategyId:
    DYNAMIC_SETTLING = ReplanningStrategy.DYNAMIC_SETTLING.value
    SELECTOR_SUBSTITUTION = ReplanningStrategy.SELECTOR_SUBSTITUTION.value
    MODAL_DISMISSAL = ReplanningStrategy.EPHEMERAL_OBSTRUCTION_MITIGATION.value
    ALTERNATIVE_NAVIGATION = ReplanningStrategy.ALTERNATIVE_NAVIGATION_PATH.value
    ALTERNATIVE_STEP_FALLBACK = "alternative_step_fallback"


class BaseRecoveryStrategy(ABC):
    """Abstract protocol for an adaptive recovery strategy."""

    strategy_id: str
    name: str
    risk_level: str
    estimated_cost: int
    supported_deviations: set[str]

    @abstractmethod
    def check_applicability(
        self,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord],
        remaining_budget: AdaptiveExecutionBudget,
        history: list[StrategyExecutionAttempt],
    ) -> StrategyApplicability:
        """Determine whether this strategy is applicable given the failure report and evidence."""
        pass

    @abstractmethod
    def generate_candidate(
        self,
        planner: AdaptiveWorkflowPlanner,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord],
        planning_budget: AdaptivePlanningBudget,
        parent_rev_id: str | None,
        rev_num: int,
    ) -> WorkflowRevision:
        """Synthesize a candidate WorkflowRevision."""
        pass


# ===========================================================================
# Concrete Strategy Implementations
# ===========================================================================

class DynamicSettlingStrategy(BaseRecoveryStrategy):
    strategy_id = StrategyId.DYNAMIC_SETTLING
    name = "Dynamic Settling (Passive Observation)"
    risk_level = StrategyRiskLevel.LOW.value
    estimated_cost = 0  # 0 physical actions
    supported_deviations = {
        DeviationType.INSUFFICIENT_EVIDENCE.value,
        DeviationType.ACTION_TIMEOUT.value,
    }

    def check_applicability(
        self,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord],
        remaining_budget: AdaptiveExecutionBudget,
        history: list[StrategyExecutionAttempt],
    ) -> StrategyApplicability:
        # Require supported deviation
        if deviation_report.deviation_type not in self.supported_deviations:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason=f"Deviation '{deviation_report.deviation_type}' not supported by dynamic settling.",
            )

        # Invariant: Must have sufficient evidence of execution state and confirmed dispatch
        if not deviation_report.has_sufficient_evidence:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason="INSUFFICIENT_EVIDENCE cannot generate dynamic settling without confirmed execution evidence.",
            )

        # Invariant: Dispatched action must be confirmed
        failed_sid = deviation_report.step_id
        failed_rec = next((r for r in execution_evidence if r.step_id == failed_sid), None)
        if failed_rec:
            act_res = failed_rec.action_result or {}
            if act_res.get("dispatched") is False:
                return StrategyApplicability(
                    strategy_id=self.strategy_id,
                    is_applicable=False,
                    reason="Dynamic settling requires confirmed action dispatch; step was aborted before dispatch.",
                )

        if not deviation_report.is_potentially_recoverable:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason="Deviation marked unrecoverable in state assessment.",
            )

        # Check prior attempts: avoid repeating settling twice for the same step
        prior_settle = any(h.strategy_id == self.strategy_id for h in history)
        if prior_settle:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason="Dynamic settling has already been attempted for this step without resolution.",
            )

        return StrategyApplicability(
            strategy_id=self.strategy_id,
            is_applicable=True,
            confidence=deviation_report.confidence,
            expected_benefit=0.85,
            risk_level=self.risk_level,
            estimated_cost=self.estimated_cost,
            reason="Confirmed execution with inconclusive transition; passive settling condition applicable.",
            required_evidence=["confirmed_dispatch", "inconclusive_transition"],
        )

    def generate_candidate(
        self,
        planner: AdaptiveWorkflowPlanner,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord],
        planning_budget: AdaptivePlanningBudget,
        parent_rev_id: str | None,
        rev_num: int,
    ) -> WorkflowRevision:
        return planner._propose_dynamic_settling(
            original_workflow=original_workflow,
            deviation_report=deviation_report,
            execution_evidence=execution_evidence,
            budget=planning_budget,
            parent_rev_id=parent_rev_id,
            rev_num=rev_num,
        )


class SelectorSubstitutionStrategy(BaseRecoveryStrategy):
    strategy_id = StrategyId.SELECTOR_SUBSTITUTION
    name = "Selector Substitution"
    risk_level = StrategyRiskLevel.LOW.value
    estimated_cost = 1  # 1 physical interaction
    supported_deviations = {
        DeviationType.SELECTOR_NOT_FOUND.value,
        DeviationType.SELECTOR_INTERACTION_BLOCKED.value,
    }

    def check_applicability(
        self,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord],
        remaining_budget: AdaptiveExecutionBudget,
        history: list[StrategyExecutionAttempt],
    ) -> StrategyApplicability:
        if deviation_report.deviation_type not in self.supported_deviations:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason=f"Deviation '{deviation_report.deviation_type}' not supported by selector substitution.",
            )

        failed_step = original_workflow.steps.get(deviation_report.step_id)
        if not failed_step or not failed_step.action:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason=f"Step '{deviation_report.step_id}' does not have an action to substitute.",
            )

        # Invariant: Disabled or hidden elements cannot be bypassed
        expl = deviation_report.explanation.lower()
        obs_str = str(deviation_report.observed_state).lower()
        if "disabled" in expl or "disabled" in obs_str:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason="Disabled UI elements cannot be bypassed via selector substitution.",
            )
        if "hidden" in expl or "obscured" in expl or "not visible" in expl or "hidden" in obs_str:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason="Hidden or obscured UI elements cannot be bypassed via selector substitution.",
            )

        # Invariant: Missing selector requires confirmed page readiness
        if deviation_report.observed_state.get("page_ready") is False:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason="Selector substitution requires confirmed page readiness.",
            )

        # Check budget availability
        if remaining_budget.actions_attempted + self.estimated_cost > remaining_budget.max_total_actions:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason="Global physical action budget exhausted for selector substitution.",
            )

        # Profile check: verified equivalent selector must exist
        has_verified_selector = False
        if capability_profile and capability_profile.capabilities:
            failed_target = failed_step.action.selector or ""
            for cap in capability_profile.capabilities.values():
                selectors = cap.attributes.get("selectors") or []
                if any(s != failed_target for s in selectors):
                    has_verified_selector = True
                    break

        if not has_verified_selector:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason="No verified equivalent selector found in capability profile.",
            )

        return StrategyApplicability(
            strategy_id=self.strategy_id,
            is_applicable=True,
            confidence=deviation_report.confidence,
            expected_benefit=0.80,
            risk_level=self.risk_level,
            estimated_cost=self.estimated_cost,
            reason="Verified alternative selector available in capability profile.",
            required_evidence=["verified_selectors", "confirmed_page_readiness"],
        )

    def generate_candidate(
        self,
        planner: AdaptiveWorkflowPlanner,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord],
        planning_budget: AdaptivePlanningBudget,
        parent_rev_id: str | None,
        rev_num: int,
    ) -> WorkflowRevision:
        return planner._propose_selector_substitution(
            original_workflow=original_workflow,
            deviation_report=deviation_report,
            capability_profile=capability_profile,
            budget=planning_budget,
            parent_rev_id=parent_rev_id,
            rev_num=rev_num,
        )


class ModalDismissalStrategy(BaseRecoveryStrategy):
    strategy_id = StrategyId.MODAL_DISMISSAL
    name = "Ephemeral Modal Dismissal"
    risk_level = StrategyRiskLevel.MEDIUM.value
    estimated_cost = 1  # 1 dismissal click
    supported_deviations = {
        DeviationType.EPHEMERAL_MODAL_PRESENT.value,
        DeviationType.SELECTOR_INTERACTION_BLOCKED.value,
    }

    def check_applicability(
        self,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord],
        remaining_budget: AdaptiveExecutionBudget,
        history: list[StrategyExecutionAttempt],
    ) -> StrategyApplicability:
        if deviation_report.deviation_type not in self.supported_deviations:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason=f"Deviation '{deviation_report.deviation_type}' not supported by modal dismissal.",
            )

        modal_data = deviation_report.observed_state.get("blocking_modal") or deviation_report.observed_state.get("modal")
        if not modal_data:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason="No modal observation present in runtime deviation report.",
            )

        # Check dismiss control safety
        controls = modal_data.get("controls") if isinstance(modal_data, dict) else getattr(modal_data, "controls", [])
        safe_ctrl_found = False
        for ctrl in controls or []:
            c_text = ((ctrl.get("text") if isinstance(ctrl, dict) else getattr(ctrl, "text", "")) or "").lower()
            c_aria = ((ctrl.get("aria_label") if isinstance(ctrl, dict) else getattr(ctrl, "aria_label", "")) or "").lower()
            combined = f"{c_text} {c_aria}".strip()
            if any(kw in combined for kw in AMBIGUOUS_MODAL_KEYWORDS):
                continue
            if any(kw in combined for kw in ("close", "dismiss", "cancel", "not now", "skip", "x")):
                safe_ctrl_found = True
                break

        if not safe_ctrl_found:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason="Modal lacks safe, unambiguous dismissal control (consent or ambiguous controls rejected).",
            )

        return StrategyApplicability(
            strategy_id=self.strategy_id,
            is_applicable=True,
            confidence=deviation_report.confidence,
            expected_benefit=0.75,
            risk_level=self.risk_level,
            estimated_cost=self.estimated_cost,
            reason="Unambiguous, non-consent modal dismissal control detected.",
            required_evidence=["modal_dialog_present", "safe_dismiss_control"],
        )

    def generate_candidate(
        self,
        planner: AdaptiveWorkflowPlanner,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord],
        planning_budget: AdaptivePlanningBudget,
        parent_rev_id: str | None,
        rev_num: int,
    ) -> WorkflowRevision:
        return planner._propose_modal_dismissal(
            original_workflow=original_workflow,
            deviation_report=deviation_report,
            budget=planning_budget,
            parent_rev_id=parent_rev_id,
            rev_num=rev_num,
        )


class AlternativeNavigationStrategy(BaseRecoveryStrategy):
    strategy_id = StrategyId.ALTERNATIVE_NAVIGATION
    name = "Alternative Navigation Path"
    risk_level = StrategyRiskLevel.MEDIUM.value
    estimated_cost = 2  # Navigation + verification
    supported_deviations = {
        DeviationType.UNEXPECTED_NAVIGATION.value,
        DeviationType.POSTCONDITION_FAILED.value,
    }

    def check_applicability(
        self,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord],
        remaining_budget: AdaptiveExecutionBudget,
        history: list[StrategyExecutionAttempt],
    ) -> StrategyApplicability:
        if deviation_report.deviation_type not in self.supported_deviations:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason=f"Deviation '{deviation_report.deviation_type}' not supported by alternative navigation.",
            )

        failed_step = original_workflow.steps.get(deviation_report.step_id)
        if not failed_step or failed_step.step_type != WorkflowStepType.NAVIGATION.value:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason="Alternative navigation is only applicable to navigation steps.",
            )

        # Route check
        alt_route = ""
        if capability_profile and capability_profile.capabilities:
            for cap in capability_profile.capabilities.values():
                routes = cap.attributes.get("navigation_routes") or []
                if routes and failed_step.action:
                    cur_sel = failed_step.action.selector or failed_step.action.value or ""
                    for r in routes:
                        if r != cur_sel and same_origin(r, capability_profile.base_url):
                            alt_route = r
                            break
                if alt_route:
                    break

        if not alt_route:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason="No verified same-origin alternative navigation route found.",
            )

        return StrategyApplicability(
            strategy_id=self.strategy_id,
            is_applicable=True,
            confidence=deviation_report.confidence,
            expected_benefit=0.70,
            risk_level=self.risk_level,
            estimated_cost=self.estimated_cost,
            reason="Verified alternative navigation route available in capability profile.",
            required_evidence=["verified_alternative_route", "same_origin_confirmed"],
        )

    def generate_candidate(
        self,
        planner: AdaptiveWorkflowPlanner,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord],
        planning_budget: AdaptivePlanningBudget,
        parent_rev_id: str | None,
        rev_num: int,
    ) -> WorkflowRevision:
        return planner._propose_alternative_navigation(
            original_workflow=original_workflow,
            deviation_report=deviation_report,
            capability_profile=capability_profile,
            budget=planning_budget,
            parent_rev_id=parent_rev_id,
            rev_num=rev_num,
        )


class AlternativeStepFallbackStrategy(BaseRecoveryStrategy):
    strategy_id = StrategyId.ALTERNATIVE_STEP_FALLBACK
    name = "Alternative Step Fallback"
    risk_level = StrategyRiskLevel.LOW.value
    estimated_cost = 1
    supported_deviations = {
        DeviationType.SELECTOR_NOT_FOUND.value,
        DeviationType.SELECTOR_INTERACTION_BLOCKED.value,
        DeviationType.ACTION_TIMEOUT.value,
        DeviationType.POSTCONDITION_FAILED.value,
    }

    def check_applicability(
        self,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord],
        remaining_budget: AdaptiveExecutionBudget,
        history: list[StrategyExecutionAttempt],
    ) -> StrategyApplicability:
        failed_step = original_workflow.steps.get(deviation_report.step_id)
        if not failed_step or not failed_step.alternative_step_ids:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason=f"Step '{deviation_report.step_id}' has no pre-defined alternative steps in workflow DAG.",
            )

        # Find unattempted alternative step
        executed_sids = {r.step_id for r in execution_evidence}
        available_alts = [sid for sid in failed_step.alternative_step_ids if sid in original_workflow.steps and sid not in executed_sids]
        if not available_alts:
            return StrategyApplicability(
                strategy_id=self.strategy_id,
                is_applicable=False,
                reason="All pre-defined alternative steps have already been attempted or do not exist in workflow definition.",
            )

        return StrategyApplicability(
            strategy_id=self.strategy_id,
            is_applicable=True,
            confidence=0.88,
            expected_benefit=0.78,
            risk_level=self.risk_level,
            estimated_cost=self.estimated_cost,
            reason=f"Pre-defined alternative step '{available_alts[0]}' ready in workflow DAG.",
            required_evidence=["dag_alternative_step_defined"],
        )

    def generate_candidate(
        self,
        planner: AdaptiveWorkflowPlanner,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord],
        planning_budget: AdaptivePlanningBudget,
        parent_rev_id: str | None,
        rev_num: int,
    ) -> WorkflowRevision:
        failed_sid = deviation_report.step_id
        failed_step = original_workflow.steps.get(failed_sid)
        if not failed_step or not failed_step.alternative_step_ids:
            return WorkflowRevision(
                revision_id=f"rev_{original_workflow.workflow_id}_{rev_num}_no_fallback",
                workflow_id=original_workflow.workflow_id,
                parent_revision_id=parent_rev_id,
                revision_number=rev_num,
                strategy_applied=self.strategy_id,
                rationale="Step has no alternative step IDs defined.",
                validation_status="rejected",
                rejection_reasons=["Step lacks alternative_step_ids."],
            )

        executed_sids = {r.step_id for r in execution_evidence}
        available_alts = [sid for sid in failed_step.alternative_step_ids if sid in original_workflow.steps and sid not in executed_sids]
        alt_sid = available_alts[0]

        new_steps = copy.deepcopy(original_workflow.steps)
        # Remove primary failed step from workflow DAG and adjust prerequisites
        alt_step = new_steps[alt_sid]
        alt_step.prerequisites = list(failed_step.prerequisites)

        # Redirect any downstream steps depending on failed_sid to depend on alt_sid
        for sid, s in new_steps.items():
            if sid != alt_sid and failed_sid in s.prerequisites:
                s.prerequisites = [alt_sid if p == failed_sid else p for p in s.prerequisites]

        new_steps.pop(failed_sid, None)

        rev_id = f"rev_{original_workflow.workflow_id}_{rev_num}_{alt_sid}"
        revised_wf = SynthesizedWorkflow(
            workflow_id=original_workflow.workflow_id,
            name=f"{original_workflow.name} (Alt Step {alt_sid})",
            description=original_workflow.description,
            objective=original_workflow.objective,
            category=original_workflow.category,
            steps=new_steps,
            read_only=original_workflow.read_only,
            risk_level=original_workflow.risk_level,
            estimated_cost_ms=original_workflow.estimated_cost_ms,
            provenance=original_workflow.provenance,
            parent_workflow_id=original_workflow.workflow_id,
            revision_number=rev_num,
            revision_id=rev_id,
            revision_ancestry=[original_workflow.workflow_id],
        )

        return WorkflowRevision(
            revision_id=rev_id,
            workflow_id=original_workflow.workflow_id,
            parent_revision_id=parent_rev_id,
            revision_number=rev_num,
            modified_step_ids=[alt_sid],
            inserted_step_ids=[],
            removed_step_ids=[failed_sid],
            strategy_applied=self.strategy_id,
            rationale=f"Switched from failed step '{failed_sid}' to alternative step '{alt_sid}'.",
            supporting_evidence=[f"Alternative step {alt_sid} defined in workflow DAG."],
            evidence_fingerprint=deviation_report.evidence_fingerprint,
            revised_workflow=revised_wf,
            validation_status="valid",
        )


# ===========================================================================
# 2. Strategy Registry & Deterministic Ranker
# ===========================================================================

class StrategyRegistry:
    """Registry managing recovery strategies and evaluating runtime applicability."""

    def __init__(self) -> None:
        self._strategies: dict[str, BaseRecoveryStrategy] = {}
        self._register_default_strategies()

    def _register_default_strategies(self) -> None:
        self.register(DynamicSettlingStrategy())
        self.register(SelectorSubstitutionStrategy())
        self.register(ModalDismissalStrategy())
        self.register(AlternativeStepFallbackStrategy())
        self.register(AlternativeNavigationStrategy())

    def register(self, strategy: BaseRecoveryStrategy) -> None:
        self._strategies[strategy.strategy_id] = strategy

    def get(self, strategy_id: str) -> BaseRecoveryStrategy | None:
        return self._strategies.get(strategy_id)

    def list_strategies(self) -> list[BaseRecoveryStrategy]:
        return list(self._strategies.values())

    def evaluate_all(
        self,
        original_workflow: SynthesizedWorkflow,
        deviation_report: StateDeviationReport,
        capability_profile: ApplicationCapabilityProfile | None,
        execution_evidence: list[WorkflowStepExecutionRecord],
        remaining_budget: AdaptiveExecutionBudget,
        history: list[StrategyExecutionAttempt],
    ) -> list[tuple[BaseRecoveryStrategy, StrategyApplicability]]:
        """Evaluate applicability across all registered strategies in deterministic order."""
        results = []
        for sid in sorted(self._strategies.keys()):
            strat = self._strategies[sid]
            app = strat.check_applicability(
                original_workflow=original_workflow,
                deviation_report=deviation_report,
                capability_profile=capability_profile,
                execution_evidence=execution_evidence,
                remaining_budget=remaining_budget,
                history=history,
            )
            results.append((strat, app))
        return results


class StrategyRanker:
    """Deterministic, risk-aware multi-factor strategy ranking engine."""

    # Canonical deterministic priority ordering for tie-breaking
    CANONICAL_PRIORITY: list[str] = [
        StrategyId.DYNAMIC_SETTLING,
        StrategyId.SELECTOR_SUBSTITUTION,
        StrategyId.MODAL_DISMISSAL,
        StrategyId.ALTERNATIVE_STEP_FALLBACK,
        StrategyId.ALTERNATIVE_NAVIGATION,
    ]

    @classmethod
    def rank_candidates(
        cls,
        evaluations: list[tuple[BaseRecoveryStrategy, StrategyApplicability]],
        history: list[StrategyExecutionAttempt],
        remaining_budget: AdaptiveExecutionBudget,
    ) -> list[CandidateRanking]:
        """Compute deterministic multi-factor rankings for all applicable strategies."""
        rankings: list[CandidateRanking] = []

        for strat, app in evaluations:
            if not app.is_applicable:
                rankings.append(
                    CandidateRanking(
                        strategy_id=strat.strategy_id,
                        score=-1.0,
                        rank=999,
                        risk_level=app.risk_level,
                        confidence=app.confidence,
                        estimated_cost=app.estimated_cost,
                        expected_benefit=app.expected_benefit,
                        rationale=app.reason,
                        is_eligible=False,
                        ineligibility_reason=app.reason,
                    )
                )
                continue

            # Invariant: Physical cost must not exceed remaining budget
            if remaining_budget.actions_attempted + app.estimated_cost > remaining_budget.max_total_actions:
                reason = f"Estimated action cost ({app.estimated_cost}) exceeds remaining action budget ({remaining_budget.max_total_actions - remaining_budget.actions_attempted})."
                rankings.append(
                    CandidateRanking(
                        strategy_id=strat.strategy_id,
                        score=-1.0,
                        rank=999,
                        risk_level=app.risk_level,
                        confidence=app.confidence,
                        estimated_cost=app.estimated_cost,
                        expected_benefit=app.expected_benefit,
                        rationale=reason,
                        is_eligible=False,
                        ineligibility_reason=reason,
                    )
                )
                continue

            # Multi-factor score computation:
            # Score = 0.35 * benefit + 0.30 * confidence - 0.20 * risk - 0.15 * cost - 0.25 * history
            risk_penalty = 0.0
            if app.risk_level == StrategyRiskLevel.MEDIUM.value:
                risk_penalty = 0.4
            elif app.risk_level == StrategyRiskLevel.HIGH.value:
                risk_penalty = 0.8

            cost_penalty = min(1.0, app.estimated_cost / 3.0)
            prior_attempt_count = sum(1 for h in history if h.strategy_id == strat.strategy_id)
            history_penalty = 0.3 * prior_attempt_count

            score = (
                0.35 * app.expected_benefit
                + 0.30 * app.confidence
                - 0.20 * risk_penalty
                - 0.15 * cost_penalty
                - 0.25 * history_penalty
            )

            rankings.append(
                CandidateRanking(
                    strategy_id=strat.strategy_id,
                    score=score,
                    rank=0,
                    risk_level=app.risk_level,
                    confidence=app.confidence,
                    estimated_cost=app.estimated_cost,
                    expected_benefit=app.expected_benefit,
                    rationale=app.reason,
                    is_eligible=True,
                )
            )

        # Sort eligible candidates deterministically:
        # Primary: Score descending (rounded to 4 decimal places)
        # Secondary: Canonical priority index ascending
        eligible = [r for r in rankings if r.is_eligible]
        ineligible = [r for r in rankings if not r.is_eligible]

        def sort_key(cr: CandidateRanking):
            prio = cls.CANONICAL_PRIORITY.index(cr.strategy_id) if cr.strategy_id in cls.CANONICAL_PRIORITY else 99
            return (-round(cr.score, 4), prio, cr.strategy_id)

        eligible.sort(key=sort_key)

        for i, r in enumerate(eligible, start=1):
            r.rank = i

        return eligible + ineligible


# ===========================================================================
# 3. Multi-Strategy Orchestrator Engine
# ===========================================================================

class MultiStrategyOrchestrator:
    """Coordinates deterministic evaluation, ranking, adoption, and sub-DAG execution across strategies."""

    def __init__(
        self,
        base_url: str = "",
        db_url: str | None = None,
        allow_mutations: bool = False,
        registry: StrategyRegistry | None = None,
        ranker: type[StrategyRanker] = StrategyRanker,
        engine: WorkflowExecutionEngine | None = None,
        assessment_engine: RuntimeStateAssessment | None = None,
        planner: AdaptiveWorkflowPlanner | None = None,
        planning_budget: AdaptivePlanningBudget | None = None,
        execution_budget: AdaptiveExecutionBudget | None = None,
        recovery_analyzer: Any = None,
    ) -> None:
        self.recovery_analyzer = recovery_analyzer
        self.recovery_log: list[dict[str, Any]] = []
        self.on_recovery: Callable[[dict[str, Any]], None] | None = None
        self.base_url = base_url
        if db_url == ":memory:":
            self.db_url = f"file:orch_mem_{uuid4().hex[:12]}?mode=memory&cache=shared"
        else:
            self.db_url = db_url
        self.allow_mutations = allow_mutations
        self.registry = registry or StrategyRegistry()
        self.ranker = ranker
        self.engine = engine or WorkflowExecutionEngine(
            base_url=base_url, db_url=self.db_url, allow_mutations=allow_mutations
        )
        self.assessment_engine = assessment_engine or RuntimeStateAssessment(base_url=base_url)
        self.planner = planner or AdaptiveWorkflowPlanner(
            base_url=base_url, allow_mutations=allow_mutations
        )
        self.planning_budget = planning_budget or AdaptivePlanningBudget()
        self.execution_budget = execution_budget or AdaptiveExecutionBudget()
        self.safety_gate = WorkflowRuntimeSafetyGate(base_url=base_url, allow_mutations=allow_mutations)

    def orchestrate(
        self,
        workflow: SynthesizedWorkflow,
        capability_profile: ApplicationCapabilityProfile | None = None,
        page: Any = None,
        run_id: str = "",
        execution_id: str = "",
        credentials: Credentials | None = None,
    ) -> AdaptiveExecutionReport:
        """Execute workflow deterministically with multi-strategy ranking and fallback recovery."""
        if capability_profile and capability_profile.base_url:
            if not self.base_url:
                self.base_url = capability_profile.base_url
            if not self.safety_gate.base_url:
                self.safety_gate.base_url = capability_profile.base_url

        run_id = run_id or f"run_{uuid4().hex[:10]}"
        execution_id = execution_id or f"exec_{uuid4().hex[:12]}"
        orchestration_id = f"orch_{uuid4().hex[:12]}"
        lock_token = f"lock_{uuid4().hex[:12]}"
        t0 = time.perf_counter()

        # 1. Acquire execution lock
        acquired = acquire_execution_lock(execution_id, lock_token, self.db_url)
        if not acquired:
            msg = f"Execution '{execution_id}' is locked by another controller process; parallel execution prohibited."
            logger.error(msg)
            return AdaptiveExecutionReport(
                execution_id=execution_id,
                workflow_id=workflow.workflow_id,
                run_id=run_id,
                final_status=WorkflowExecutionOutcome.BLOCKED.value,
                termination_reason=msg,
                total_duration_ms=0.0,
                planning_budget=self.planning_budget.to_dict(),
                execution_budget=self.execution_budget.to_dict(),
            )

        orch_record = WorkflowOrchestrationRecord(
            orchestration_id=orchestration_id,
            execution_id=execution_id,
            run_id=run_id,
            workflow_id=workflow.workflow_id,
            status=OrchestrationStatus.IN_PROGRESS.value,
        )
        save_workflow_orchestration(orch_record, self.db_url)

        try:
            return self._execute_orchestration_loop(
                workflow=workflow,
                capability_profile=capability_profile,
                page=page,
                run_id=run_id,
                execution_id=execution_id,
                credentials=credentials,
                lock_token=lock_token,
                orch_record=orch_record,
                t0=t0,
            )
        finally:
            release_execution_lock(execution_id, lock_token, self.db_url)

    def _execute_orchestration_loop(
        self,
        workflow: SynthesizedWorkflow,
        capability_profile: ApplicationCapabilityProfile | None,
        page: Any,
        run_id: str,
        execution_id: str,
        credentials: Credentials | None,
        lock_token: str,
        orch_record: WorkflowOrchestrationRecord,
        t0: float,
    ) -> AdaptiveExecutionReport:
        current_workflow = workflow
        completed_step_ids: dict[str, str] = {}
        all_step_records: dict[str, WorkflowStepExecutionRecord] = {}
        invalidated_step_ids: list[str] = []
        applied_revisions: list[WorkflowRevision] = []
        replanning_decisions: list[WorkflowReplanningDecision] = []
        evaluated_fingerprints: set[str] = set()
        strategy_history: list[StrategyExecutionAttempt] = []

        while True:
            # 1. Lock fencing check
            if not verify_execution_lock(execution_id, lock_token, self.db_url):
                msg = f"Execution lock fenced: orchestrator '{lock_token}' lost ownership of execution '{execution_id}'."
                logger.error(msg)
                orch_record.status = OrchestrationStatus.BLOCKED.value
                orch_record.final_status = WorkflowExecutionOutcome.BLOCKED.value
                orch_record.quarantine_reason = msg
                save_workflow_orchestration(orch_record, self.db_url)
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.BLOCKED.value,
                    reason=msg,
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            renew_execution_lock(execution_id, lock_token, self.db_url)

            # 2. Check adaptive cycle and action budget
            can_cycle, cycle_reason = self.execution_budget.can_continue_adaptive_cycle()
            can_act, act_reason = self.execution_budget.can_dispatch_action()
            if not can_cycle or not can_act:
                reason = cycle_reason if not can_cycle else act_reason
                orch_record.status = OrchestrationStatus.EXHAUSTED.value
                orch_record.final_status = WorkflowExecutionOutcome.BLOCKED.value
                orch_record.quarantine_reason = reason
                save_workflow_orchestration(orch_record, self.db_url)
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.BLOCKED.value,
                    reason=reason,
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            self.execution_budget.record_adaptive_cycle()

            # Deep-isolated snapshot of upstream state (only retain steps present in current_workflow)
            isolated_completed_steps = {sid: st for sid, st in completed_step_ids.items() if sid in current_workflow.steps}
            isolated_step_records = {sid: copy.deepcopy(rec) for sid, rec in all_step_records.items() if sid in current_workflow.steps}

            # 3. Execute Sub-DAG
            exec_report = self.engine.execute_workflow(
                workflow=current_workflow,
                page=page,
                run_id=run_id,
                execution_id=execution_id,
                credentials=credentials,
                initial_completed_steps=isolated_completed_steps,
                initial_step_records=isolated_step_records,
                execution_budget=self.execution_budget,
                lock_token=lock_token,
                allow_dag_fallbacks=False,
            )

            # Update records with deep copies
            for sid, rec in exec_report.step_records.items():
                all_step_records[sid] = copy.deepcopy(rec)
            for sid, rec in exec_report.step_records.items():
                if rec.status == WorkflowStepOutcome.PASSED.value:
                    completed_step_ids[sid] = WorkflowStepOutcome.PASSED.value
                elif rec.status == WorkflowStepOutcome.SKIPPED.value:
                    completed_step_ids[sid] = WorkflowStepOutcome.SKIPPED.value

            # If workflow passed cleanly, orchestration succeeded!
            if exec_report.status == WorkflowExecutionOutcome.PASSED.value:
                self._close_recovery(succeeded=True)
                if strategy_history and strategy_history[-1].execution_outcome == "adopted":
                    strategy_history[-1].execution_outcome = WorkflowExecutionOutcome.PASSED.value
                orch_record.status = OrchestrationStatus.SUCCESS.value
                orch_record.final_status = WorkflowExecutionOutcome.PASSED.value
                orch_record.strategy_history = [a.to_dict() for a in strategy_history]
                orch_record.remaining_budget = self.execution_budget.to_dict()
                save_workflow_orchestration(orch_record, self.db_url)
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.PASSED.value,
                    reason="Workflow executed to successful completion.",
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            # Update outcome for latest adopted attempt if sub-DAG failed
            self._close_recovery(succeeded=False)
            if strategy_history and strategy_history[-1].execution_outcome == "adopted":
                strategy_history[-1].execution_outcome = WorkflowExecutionOutcome.FAILED.value

            # 4. Identify Failed Step & Assess State
            failed_sid = self._find_failed_step_id(exec_report, current_workflow)
            failed_record = all_step_records.get(failed_sid)
            failed_step = current_workflow.steps.get(failed_sid) if failed_sid else None
            if not failed_sid or not failed_record:
                # No clear step failure
                orch_record.status = OrchestrationStatus.SAFE_FAILURE.value
                orch_record.final_status = exec_report.status
                save_workflow_orchestration(orch_record, self.db_url)
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=exec_report.status,
                    reason="Execution failed without attributable step record.",
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            # Look at the live page before deciding anything (observation only)
            analysis = None
            if self.recovery_analyzer is not None and page is not None and failed_step is not None and failed_step.action:
                analysis = self.recovery_analyzer.analyze(page, failed_step, failed_record)
                self.recovery_log.append({"step_id": failed_sid, "analysis": describe_analysis(analysis), "strategy": "", "outcome": "not_attempted", "detail": ""})

            # Check for quarantine invariant: consequential action uncertain.
            # A result that is visible by now is no longer uncertain and may be observed again.
            observable_result = analysis is not None and analysis.objective_already_met
            if not observable_result and self._is_uncertain_consequential_action(failed_record, failed_step):
                msg = f"Step '{failed_sid}' ({failed_record.action_type}) has uncertain side effects; orchestration quarantined."
                logger.error(msg)
                orch_record.status = OrchestrationStatus.QUARANTINED.value
                orch_record.final_status = WorkflowExecutionOutcome.BLOCKED.value
                orch_record.quarantine_reason = msg
                save_workflow_orchestration(orch_record, self.db_url)
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.BLOCKED.value,
                    reason=msg,
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            # Perform Runtime State Assessment
            failed_step = current_workflow.steps.get(failed_sid)
            deviation_report = self.assessment_engine.assess(
                step_id=failed_record.step_id,
                capability_profile=capability_profile,
                step=failed_step,
                safety_decision=failed_record.safety_decision or "approved",
                safety_reason=failed_record.safety_reason or "",
                **self._assessment_evidence(failed_record, analysis),
            )

            orch_record.deviation = deviation_report.to_dict()

            # Check unrecoverable boundaries
            if not deviation_report.is_potentially_recoverable:
                reason = f"Deviation '{deviation_report.deviation_type}' is unrecoverable: {deviation_report.explanation}"
                orch_record.status = OrchestrationStatus.SAFE_FAILURE.value
                orch_record.final_status = WorkflowExecutionOutcome.FAILED.value
                orch_record.quarantine_reason = reason
                save_workflow_orchestration(orch_record, self.db_url)
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.FAILED.value,
                    reason=reason,
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            # 5. Evaluate All Strategies & Rank Candidates
            evaluations = self.registry.evaluate_all(
                original_workflow=current_workflow,
                deviation_report=deviation_report,
                capability_profile=capability_profile,
                execution_evidence=list(all_step_records.values()),
                remaining_budget=self.execution_budget,
                history=strategy_history,
            )

            rankings = self.ranker.rank_candidates(
                evaluations=evaluations,
                history=strategy_history,
                remaining_budget=self.execution_budget,
            )

            orch_record.candidate_rankings = [r.to_dict() for r in rankings]
            save_workflow_orchestration(orch_record, self.db_url)

            eligible_rankings = [r for r in rankings if r.is_eligible]
            if not eligible_rankings:
                reason = "No eligible recovery strategies remain for current deviation."
                orch_record.status = OrchestrationStatus.SAFE_FAILURE.value
                orch_record.final_status = WorkflowExecutionOutcome.FAILED.value
                save_workflow_orchestration(orch_record, self.db_url)
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.FAILED.value,
                    reason=reason,
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

            # 6. Sequential Strategy Candidate Generation & Fallback Loop
            candidate_adopted = False

            for ranking in eligible_rankings:
                strategy = self.registry.get(ranking.strategy_id)
                if not strategy:
                    continue

                attempt_num = len(strategy_history) + 1
                orch_record.current_strategy = strategy.strategy_id
                save_workflow_orchestration(orch_record, self.db_url)

                # Check planning budget before generating candidate
                can_replan, bgt_reason = self.planning_budget.can_replan()
                if not can_replan:
                    orch_record.status = OrchestrationStatus.EXHAUSTED.value
                    save_workflow_orchestration(orch_record, self.db_url)
                    return self._finalize_report(
                        execution_id=execution_id,
                        workflow_id=current_workflow.workflow_id,
                        run_id=run_id,
                        status=WorkflowExecutionOutcome.BLOCKED.value,
                        reason=f"Planning budget exhausted: {bgt_reason}",
                        t0=t0,
                        revisions=applied_revisions,
                        decisions=replanning_decisions,
                        completed=list(completed_step_ids.keys()),
                        invalidated=invalidated_step_ids,
                        records=all_step_records,
                    )

                self.planning_budget.consume_cycle()
                parent_rev_id = applied_revisions[-1].revision_id if applied_revisions else None
                rev_num = len(applied_revisions) + 1

                candidate = strategy.generate_candidate(
                    planner=self.planner,
                    original_workflow=current_workflow,
                    deviation_report=deviation_report,
                    capability_profile=capability_profile,
                    execution_evidence=list(all_step_records.values()),
                    planning_budget=self.planning_budget,
                    parent_rev_id=parent_rev_id,
                    rev_num=rev_num,
                )

                # Deduplication and Safety Validation
                if candidate.revised_workflow is not None:
                    c_fp = compute_candidate_fingerprint(candidate.revised_workflow, candidate.strategy_applied)
                    candidate.candidate_fingerprint = c_fp

                    if c_fp in evaluated_fingerprints:
                        candidate.validation_status = "rejected"
                        candidate.rejection_reasons.append("Duplicate candidate fingerprint suppressed.")
                        candidate.revised_workflow = None

                    # Check Ping-Pong
                    for prev_rev in applied_revisions:
                        if prev_rev.candidate_fingerprint == c_fp:
                            candidate.validation_status = "rejected"
                            candidate.rejection_reasons.append("Ping-pong cycle detected against lineage.")
                            candidate.revised_workflow = None
                            break

                is_valid, val_errors = self._validate_candidate_pre_adoption(candidate, current_workflow)
                if not is_valid or candidate.validation_status != "valid" or candidate.revised_workflow is None:
                    reasons = val_errors or candidate.rejection_reasons or ["Pre-adoption validation failed."]
                    attempt = StrategyExecutionAttempt(
                        attempt_number=attempt_num,
                        strategy_id=strategy.strategy_id,
                        revision_id=candidate.revision_id,
                        validation_status="rejected",
                        execution_outcome="rejected",
                        error_message="; ".join(reasons),
                    )
                    strategy_history.append(attempt)
                    if analysis is not None:
                        self.recovery_log[-1].update(strategy=strategy.strategy_id, outcome="rejected", detail="; ".join(reasons))
                    orch_record.strategy_history = [a.to_dict() for a in strategy_history]
                    save_workflow_orchestration(orch_record, self.db_url)

                    # Persist rejected decision
                    dec = WorkflowReplanningDecision(
                        decision_id=f"dec_{execution_id}_{len(replanning_decisions)+1}",
                        execution_id=execution_id,
                        failed_step_id=failed_sid,
                        deviation_type=deviation_report.deviation_type,
                        strategy_chosen=strategy.strategy_id,
                        chosen_revision_id=None,
                        rejected_revisions=[candidate.to_dict()],
                        rationale=f"Strategy '{strategy.strategy_id}' candidate rejected: {'; '.join(reasons)}",
                    )
                    save_workflow_replanning_decision(dec, self.db_url)
                    replanning_decisions.append(dec)

                    # Fall back to next eligible strategy!
                    logger.info("Strategy '%s' rejected (%s); falling back to next candidate.", strategy.strategy_id, reasons[0])
                    continue

                # 7. Candidate Passed Validation: Adopt Atomically
                if candidate.candidate_fingerprint:
                    evaluated_fingerprints.add(candidate.candidate_fingerprint)

                revised_wf = candidate.revised_workflow
                dec = WorkflowReplanningDecision(
                    decision_id=f"dec_{execution_id}_{len(replanning_decisions)+1}",
                    execution_id=execution_id,
                    failed_step_id=failed_sid,
                    deviation_type=deviation_report.deviation_type,
                    strategy_chosen=strategy.strategy_id,
                    chosen_revision_id=candidate.revision_id,
                    rejected_revisions=[],
                    rationale=candidate.rationale,
                )
                save_revision_and_decision(candidate, dec, execution_id=execution_id, db_url=self.db_url)
                applied_revisions.append(candidate)
                replanning_decisions.append(dec)
                orch_record.selected_revisions.append(candidate.revision_id)

                # Transitive invalidation computation
                inval_sids = self._compute_downstream_invalidation(
                    revised_workflow=revised_wf,
                    modified_step_ids=candidate.modified_step_ids or [failed_sid],
                )
                for inv_id in inval_sids:
                    if inv_id not in invalidated_step_ids:
                        invalidated_step_ids.append(inv_id)
                    completed_step_ids.pop(inv_id, None)
                    all_step_records.pop(inv_id, None)

                completed_step_ids.pop(failed_sid, None)
                all_step_records.pop(failed_sid, None)
                for rem_id in (candidate.removed_step_ids or []):
                    completed_step_ids.pop(rem_id, None)
                    all_step_records.pop(rem_id, None)
                current_workflow = revised_wf
                candidate_adopted = True
                if analysis is not None:
                    self.recovery_log[-1].update(strategy=strategy.strategy_id, outcome="adopted", detail=candidate.rationale)
                    if self.on_recovery is not None:
                        self.on_recovery(self.recovery_log[-1])

                attempt = StrategyExecutionAttempt(
                    attempt_number=attempt_num,
                    strategy_id=strategy.strategy_id,
                    revision_id=candidate.revision_id,
                    validation_status="adopted",
                    execution_outcome="adopted",
                )
                strategy_history.append(attempt)
                orch_record.strategy_history = [a.to_dict() for a in strategy_history]
                save_workflow_orchestration(orch_record, self.db_url)
                break

            if not candidate_adopted:
                # All eligible strategies were evaluated and rejected
                reason = "All eligible strategy candidates were rejected by safety or contract validation."
                orch_record.status = OrchestrationStatus.SAFE_FAILURE.value
                orch_record.final_status = WorkflowExecutionOutcome.FAILED.value
                save_workflow_orchestration(orch_record, self.db_url)
                return self._finalize_report(
                    execution_id=execution_id,
                    workflow_id=current_workflow.workflow_id,
                    run_id=run_id,
                    status=WorkflowExecutionOutcome.FAILED.value,
                    reason=reason,
                    t0=t0,
                    revisions=applied_revisions,
                    decisions=replanning_decisions,
                    completed=list(completed_step_ids.keys()),
                    invalidated=invalidated_step_ids,
                    records=all_step_records,
                )

    def _close_recovery(self, succeeded: bool) -> None:
        """A recovery counts only when the workflow then met its original expectations."""
        for entry in self.recovery_log:
            if entry["outcome"] == "adopted":
                entry["outcome"] = "recovered" if succeeded else "did_not_help"

    @staticmethod
    def _assessment_evidence(record: WorkflowStepExecutionRecord, analysis: Any) -> dict[str, Any]:
        """Evidence for the state assessment: the live analysis when there is one."""
        if analysis is None:
            return {
                "expected_state": record.pre_state, "actual_state": record.post_state,
                "transition_verification": record.transition_verification, "action_result": record.action_result,
            }
        action = record.action_result or {}
        lost = analysis.failure_kind == "session_lost"
        return {
            "expected_state": {"auth_status": "authenticated"} if lost else {},
            "actual_state": {"url": analysis.page_state.get("url", ""), "auth_status": "anonymous" if lost else ""},
            "transition_verification": None,
            "action_result": {
                "status": WorkflowStepOutcome.FAILED.value, "error": analysis.why,
                "dispatched": action.get("dispatched", False), "pre_dispatch_failure": action.get("pre_dispatch_failure", False),
            },
            "network_errors_5xx": [{"url": analysis.page_state.get("url", ""), "status": 500, "detail": analysis.why}] if analysis.failure_kind == "server_error" else None,
            "dom_observations": analysis.dom_observations,
        }

    def _validate_candidate_pre_adoption(
        self,
        candidate: WorkflowRevision,
        original_workflow: SynthesizedWorkflow,
    ) -> tuple[bool, list[str]]:
        """Validate candidate revision against DAG syntax, safety gates, and read-only invariants."""
        errors: list[str] = []
        if candidate.revised_workflow is None:
            return False, ["Candidate lacks revised workflow object."]

        rw = candidate.revised_workflow
        initial_read_only_intent = rw.read_only

        # 1. DAG Validation
        is_dag_valid, dag_err = rw.validate_dag()
        if not is_dag_valid:
            errors.append(f"Revised workflow DAG invalid: {dag_err}")

        # 2. Read-Only Assurance Invariance
        if original_workflow.read_only:
            if not initial_read_only_intent or not rw.read_only:
                errors.append("Read-only workflow cannot be revised into a mutating workflow.")
            for sid, step in rw.steps.items():
                if step.read_only_assurance not in (
                    ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
                    ReadOnlyAssurance.OBSERVED_GET_ONLY.value,
                    ReadOnlyAssurance.CANDIDATE_READ_ONLY.value,
                    "confirmed_read_only",
                    "observed_get_only",
                    "candidate_read_only",
                ):
                    errors.append(f"Step '{sid}' violates read-only assurance contract.")

        # 3. Safety Gate Verification for All Steps
        for sid, step in rw.steps.items():
            if step.action:
                is_safe, reason = self.safety_gate.evaluate_safety(step, current_url=self.base_url)
                if not is_safe:
                    errors.append(f"Step '{sid}' blocked by safety gate: {reason}")

        # 4. Condition Validation for All Steps
        supported_condition_types = {
            "url_matches", "element_visible", "element_hidden", "text_present",
            "element_count", "attribute_equals", "natural_image_dimensions",
            "no_console_errors", "no_failed_requests", "no_client_errors",
            "no_http_errors", "no_blocked_requests", "auth_state",
        } | observable_conditions.condition_types()
        for sid, step in rw.steps.items():
            for c in (step.preconditions or []):
                ctype = getattr(c, "condition_type", None) or (c.get("condition_type") if isinstance(c, dict) else None)
                if not ctype or ctype not in supported_condition_types:
                    errors.append(f"Step '{sid}' has malformed/unsupported precondition type '{ctype}'.")
            for c in (step.expected_postconditions or []):
                ctype = getattr(c, "condition_type", None) or (c.get("condition_type") if isinstance(c, dict) else None)
                if not ctype or ctype not in supported_condition_types:
                    errors.append(f"Step '{sid}' has malformed/unsupported postcondition type '{ctype}'.")

        return len(errors) == 0, errors

    def _compute_downstream_invalidation(
        self,
        revised_workflow: SynthesizedWorkflow,
        modified_step_ids: list[str],
    ) -> list[str]:
        """Compute complete transitive dependency closure for modified steps."""
        invalidated: set[str] = set()
        queue: list[str] = list(modified_step_ids)

        while queue:
            curr = queue.pop(0)
            for sid, step in revised_workflow.steps.items():
                if curr in step.prerequisites and sid not in invalidated:
                    invalidated.add(sid)
                    queue.append(sid)

        return sorted(list(invalidated))

    def _find_failed_step_id(
        self,
        exec_report: WorkflowExecutionReport,
        workflow: SynthesizedWorkflow,
    ) -> str:
        """Find the earliest step ID that failed or triggered an invalidation."""
        for sid in exec_report.execution_order:
            rec = exec_report.step_records.get(sid)
            if rec and rec.status in (
                WorkflowStepOutcome.FAILED.value,
                WorkflowStepOutcome.BLOCKED.value,
                WorkflowStepOutcome.INCONCLUSIVE.value,
            ):
                return sid
        # Fallback to any step not passed
        for sid, rec in exec_report.step_records.items():
            if rec.status != WorkflowStepOutcome.PASSED.value:
                return sid
        return ""

    def _is_uncertain_consequential_action(
        self,
        record: WorkflowStepExecutionRecord,
        step: SynthesizedWorkflowStep | None = None,
    ) -> bool:
        """Check whether an in-flight action was consequential or had uncertain outcome requiring quarantine."""
        act_type = (record.action_type or "").lower()
        safety_reason = (record.safety_reason or "").lower()
        act_res = record.action_result or {}
        err_msg = (record.error_message or "").lower()

        # Known pre-dispatch failure: if the failure occurred before physical dispatch
        # (e.g. locator resolution failed, selector not found during wait_for):
        # Physical dispatch was NOT attempted; no server-side side effect could have occurred.
        # This is a known safe failure permitting eligible fallback.
        if act_res.get("pre_dispatch_failure") is True:
            return False

        # Server-side mutation detected before or during failure:
        # Must NEVER be repeated or duplicated!
        if act_res.get("server_mutation_detected") is True:
            return True

        # Unhandled dispatch exception occurred after physical dispatch setup:
        # If not strictly confirmed read-only, physical side-effects are uncertain and cannot be safely retried.
        if act_res.get("is_unhandled_exception") is True:
            step_assurance = (step.read_only_assurance.lower() if step and step.read_only_assurance else "")
            step_side_effect = (step.side_effect.lower() if step and step.side_effect else "")
            is_confirmed_read_only = (
                (step_assurance == "confirmed_read_only" or getattr(record, "read_only_assurance", "") == "confirmed_read_only")
                and (step_side_effect in ("no_interaction", "read_only_query") or record.action_type in ("assert", "record_text", "wait_for"))
            )
            if not is_confirmed_read_only:
                return True

        consequential_keywords = {
            "consequential",
            "persistent_mutation",
            "state_mutation",
            "destructive",
            "delete",
            "mutation",
        }
        step_side_effect = (step.side_effect.lower() if step and step.side_effect else "")
        step_assurance = (step.read_only_assurance.lower() if step and step.read_only_assurance else "")

        is_consequential = (
            any(kw in safety_reason for kw in consequential_keywords)
            or any(kw in step_side_effect for kw in ("persistent_mutation", "consequential"))
            or any(kw in step_assurance for kw in ("persistent_mutation", "consequential_operation"))
            or act_type in ("delete", "post", "put", "submit", "form_submit")
        )

        was_dispatched = act_res.get("dispatched") is True
        is_timeout = act_res.get("is_timeout") is True or "timed out" in err_msg or "timeout" in err_msg

        # If consequential action was dispatched (or timed out after physical dispatch):
        if is_consequential and (was_dispatched or is_timeout):
            return True

        # Non-consequential action: if timeout occurred AFTER physical dispatch
        # and action is not confirmed read-only:
        is_confirmed_read_only = (
            (step_assurance == "confirmed_read_only" or getattr(record, "read_only_assurance", "") == "confirmed_read_only")
            and (step_side_effect in ("no_interaction", "read_only_query") or record.action_type in ("assert", "record_text", "wait_for"))
        )
        if was_dispatched and is_timeout and not is_confirmed_read_only:
            # Uncertain outcome: physical dispatch attempted but timed out, and not confirmed read-only
            return True

        return False

    def _finalize_report(
        self,
        execution_id: str,
        workflow_id: str,
        run_id: str,
        status: str,
        reason: str,
        t0: float,
        revisions: list[WorkflowRevision],
        decisions: list[WorkflowReplanningDecision],
        completed: list[str],
        invalidated: list[str],
        records: dict[str, WorkflowStepExecutionRecord],
    ) -> AdaptiveExecutionReport:
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return AdaptiveExecutionReport(
            execution_id=execution_id,
            workflow_id=workflow_id,
            run_id=run_id,
            final_status=status,
            termination_reason=reason,
            revisions_applied=revisions,
            replanning_decisions=decisions,
            completed_steps=completed,
            invalidated_steps=invalidated,
            total_actions_dispatched=self.execution_budget.actions_attempted,
            total_duration_ms=duration_ms,
            planning_budget=self.planning_budget.to_dict(),
            execution_budget=self.execution_budget.to_dict(),
            step_records=records,
        )
