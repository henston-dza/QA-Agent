"""Phase 7.3.5.5 Multi-Strategy Orchestration & Adaptive Workflow Intelligence Test Suite.

Verifies:
1. Strategy Registry (discovery, applicability, unsupported types, missing evidence, unknown state).
2. Deterministic Candidate Ranking (multi-factor scoring, risk-aware, cost-aware, history-aware, budget-aware).
3. Sequential Strategy Orchestration (1st strategy success, 1st rejected -> 2nd adopted, safe failure -> fallback, budget exhaustion).
4. Safety Invariants (consequential action quarantine, cross-origin navigation, read-only downgrade, DAG validity).
5. Persistence & Observability (transactional SQLite storage, API endpoints, candidate rankings, execution lineage).
6. End-to-End multi-strategy recovery demonstration.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from qa_agent.core.database import (
    get_workflow_orchestration,
    get_workflow_orchestrations_by_execution,
    get_workflow_replanning_decisions,
    get_workflow_revisions,
    save_workflow_execution,
    save_workflow_orchestration,
    save_workflow_step_execution,
)
from qa_agent.core.models import (
    AdaptiveExecutionBudget,
    AdaptiveExecutionReport,
    AdaptivePlanningBudget,
    ApplicationCapabilityProfile,
    CapabilityType,
    DeviationType,
    DiscoveredCapability,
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
    WorkflowRevision,
    WorkflowStepExecutionRecord,
    WorkflowStepOutcome,
    WorkflowStepType,
)
from qa_agent.exports.server import app
from qa_agent.logic.adaptive_workflow_planner import AdaptiveWorkflowPlanner
from qa_agent.logic.multi_strategy_orchestrator import (
    AlternativeNavigationStrategy,
    AlternativeStepFallbackStrategy,
    BaseRecoveryStrategy,
    DynamicSettlingStrategy,
    ModalDismissalStrategy,
    MultiStrategyOrchestrator,
    SelectorSubstitutionStrategy,
    StrategyId,
    StrategyRanker,
    StrategyRegistry,
)
from qa_agent.logic.runtime_state_assessment import RuntimeStateAssessment
from qa_agent.logic.workflow_execution_engine import WorkflowExecutionEngine


# ===========================================================================
# Fixtures & Helpers
# ===========================================================================

@pytest.fixture
def multi_db(tmp_path: Path) -> str:
    db_file = (tmp_path / "multi_strategy.db").as_posix()
    return f"sqlite:///{db_file}"


def create_sample_workflow(has_alternative: bool = False) -> SynthesizedWorkflow:
    s1 = SynthesizedWorkflowStep(
        step_id="step_nav",
        name="Navigate Home",
        step_type=WorkflowStepType.NAVIGATION.value,
        action=FunctionalAction(action="navigate", selector="https://example.com/home", value="https://example.com/home"),
        side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    s2 = SynthesizedWorkflowStep(
        step_id="step_search",
        name="Search Input",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction(action="fill", selector="input.search-main", value="query"),
        prerequisites=["step_nav"],
        side_effect=SideEffectClassification.EPHEMERAL_UI.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
        alternative_step_ids=["step_search_alt"] if has_alternative else [],
    )
    steps = {"step_nav": s1, "step_search": s2}

    if has_alternative:
        s2_alt = SynthesizedWorkflowStep(
            step_id="step_search_alt",
            name="Search Input Alt",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="fill", selector="input.search-alt", value="query"),
            prerequisites=["step_nav"],
            side_effect=SideEffectClassification.EPHEMERAL_UI.value,
            read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
        )
        steps["step_search_alt"] = s2_alt

    return SynthesizedWorkflow(
        workflow_id="wf_multi",
        name="Multi-Strategy Workflow",
        description="Testing multi-strategy recovery",
        objective="Search verification",
        category="testing",
        steps=steps,
        read_only=True,
    )


def create_sample_profile() -> ApplicationCapabilityProfile:
    cap_search = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.95,
        attributes={"selectors": ["input.search-main", "input.search-fallback"]},
    )
    cap_nav = DiscoveredCapability(
        capability_type=CapabilityType.NAVIGATION_MENU.value,
        confidence=0.90,
        attributes={"navigation_routes": ["https://example.com/home", "https://example.com/alt-home"]},
    )
    return ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={"search": cap_search, "nav": cap_nav},
    )


# ===========================================================================
# 1. Strategy Registry Unit Tests
# ===========================================================================

def test_strategy_registry_discovery():
    """All 5 core strategies are properly registered and discoverable."""
    registry = StrategyRegistry()
    strats = registry.list_strategies()
    assert len(strats) == 5

    s_ids = {s.strategy_id for s in strats}
    assert StrategyId.DYNAMIC_SETTLING in s_ids
    assert StrategyId.SELECTOR_SUBSTITUTION in s_ids
    assert StrategyId.MODAL_DISMISSAL in s_ids
    assert StrategyId.ALTERNATIVE_STEP_FALLBACK in s_ids
    assert StrategyId.ALTERNATIVE_NAVIGATION in s_ids


def test_strategy_registry_applicability_unsupported_failure():
    """Strategies reject unsupported failure classifications."""
    strat = SelectorSubstitutionStrategy()
    wf = create_sample_workflow()
    dev = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.AUTHENTICATION_LOST.value,
        confidence=0.9,
    )
    bgt = AdaptiveExecutionBudget()
    app = strat.check_applicability(wf, dev, None, [], bgt, [])
    assert app.is_applicable is False
    assert "not supported" in app.reason


def test_strategy_registry_missing_evidence_unknown_state():
    """Missing evidence keeps applicability unknown/ineligible (fail-closed)."""
    strat = DynamicSettlingStrategy()
    wf = create_sample_workflow()
    # Insufficient evidence
    dev = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.INSUFFICIENT_EVIDENCE.value,
        has_sufficient_evidence=False,
        confidence=0.5,
    )
    bgt = AdaptiveExecutionBudget()
    app = strat.check_applicability(wf, dev, None, [], bgt, [])
    assert app.is_applicable is False
    assert "INSUFFICIENT_EVIDENCE cannot generate dynamic settling" in app.reason


def test_strategy_registry_disabled_selector_inapplicable():
    """Selector substitution is strictly inapplicable when element is disabled."""
    strat = SelectorSubstitutionStrategy()
    wf = create_sample_workflow()
    dev = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_INTERACTION_BLOCKED.value,
        explanation="Element is disabled by application logic",
        observed_state={"disabled": True},
        confidence=0.9,
    )
    bgt = AdaptiveExecutionBudget()
    app = strat.check_applicability(wf, dev, None, [], bgt, [])
    assert app.is_applicable is False
    assert "Disabled UI elements cannot be bypassed" in app.reason


def test_strategy_registry_ambiguous_modal_rejected():
    """Modal dismissal is inapplicable when dialog contains ambiguous or consent controls."""
    strat = ModalDismissalStrategy()
    wf = create_sample_workflow()
    dev = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.EPHEMERAL_MODAL_PRESENT.value,
        observed_state={
            "blocking_modal": {
                "title": "Consent Dialog",
                "controls": [{"text": "Accept All", "aria_label": "Agree"}],
            }
        },
        confidence=0.9,
    )
    bgt = AdaptiveExecutionBudget()
    app = strat.check_applicability(wf, dev, None, [], bgt, [])
    assert app.is_applicable is False
    assert "consent or ambiguous controls rejected" in app.reason


# ===========================================================================
# 2. Candidate Ranking Unit Tests
# ===========================================================================

def test_deterministic_candidate_ranking():
    """Candidate ranking produces byte-for-byte identical order across repeated runs."""
    wf = create_sample_workflow(has_alternative=True)
    profile = create_sample_profile()
    dev = StateDeviationReport(
        step_id="step_search",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        observed_state={"page_ready": True},
        confidence=0.92,
        has_sufficient_evidence=True,
    )
    registry = StrategyRegistry()
    bgt = AdaptiveExecutionBudget(max_total_actions=20, actions_attempted=2)

    evals1 = registry.evaluate_all(wf, dev, profile, [], bgt, [])
    rankings1 = StrategyRanker.rank_candidates(evals1, [], bgt)

    evals2 = registry.evaluate_all(wf, dev, profile, [], bgt, [])
    rankings2 = StrategyRanker.rank_candidates(evals2, [], bgt)

    order1 = [r.strategy_id for r in rankings1]
    order2 = [r.strategy_id for r in rankings2]
    scores1 = [r.score for r in rankings1]
    scores2 = [r.score for r in rankings2]

    assert order1 == order2
    assert scores1 == scores2


def test_candidate_ranking_risk_awareness():
    """Lower risk strategies rank higher than higher risk strategies when confidence is equal."""
    wf = create_sample_workflow()
    bgt = AdaptiveExecutionBudget(max_total_actions=20, actions_attempted=2)

    app_low = StrategyApplicability(
        strategy_id="strat_low",
        is_applicable=True,
        confidence=0.9,
        expected_benefit=0.8,
        risk_level=StrategyRiskLevel.LOW.value,
        estimated_cost=1,
    )
    app_high = StrategyApplicability(
        strategy_id="strat_high",
        is_applicable=True,
        confidence=0.9,
        expected_benefit=0.8,
        risk_level=StrategyRiskLevel.HIGH.value,
        estimated_cost=1,
    )

    s_low = MagicMock(spec=BaseRecoveryStrategy, strategy_id="strat_low")
    s_high = MagicMock(spec=BaseRecoveryStrategy, strategy_id="strat_high")

    rankings = StrategyRanker.rank_candidates([(s_low, app_low), (s_high, app_high)], [], bgt)

    assert rankings[0].strategy_id == "strat_low"
    assert rankings[0].score > rankings[1].score


def test_candidate_ranking_budget_awareness():
    """A strategy whose estimated cost exceeds remaining budget is marked ineligible."""
    wf = create_sample_workflow()
    bgt = AdaptiveExecutionBudget(max_total_actions=5, actions_attempted=5)

    app = StrategyApplicability(
        strategy_id=StrategyId.SELECTOR_SUBSTITUTION,
        is_applicable=True,
        confidence=0.9,
        expected_benefit=0.8,
        risk_level=StrategyRiskLevel.LOW.value,
        estimated_cost=1,
    )
    s = MagicMock(spec=BaseRecoveryStrategy, strategy_id=StrategyId.SELECTOR_SUBSTITUTION)

    rankings = StrategyRanker.rank_candidates([(s, app)], [], bgt)
    assert len(rankings) == 1
    assert rankings[0].is_eligible is False
    assert "exceeds remaining action budget" in rankings[0].ineligibility_reason


# ===========================================================================
# 3. Sequential Multi-Strategy Orchestration Tests
# ===========================================================================

def test_orchestration_first_strategy_success(multi_db: str):
    """When the top-ranked strategy succeeds, orchestration concludes with SUCCESS."""
    wf = create_sample_workflow()
    profile = create_sample_profile()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_fail = WorkflowStepExecutionRecord(
        step_id="step_search",
        workflow_id=wf.workflow_id,
        execution_id="e_top",
        status=WorkflowStepOutcome.FAILED.value,
        action_type="fill",
        action_result={"status": "failed", "error": "Target locator input.search-main not found"},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        execution_id="e_top",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": WorkflowStepExecutionRecord(step_id="step_nav", workflow_id=wf.workflow_id, status="passed", execution_id="e_top", completed_at="2026-11-12T12:00:00Z"), "step_search": rec_fail},
        execution_order=["step_nav", "step_search"],
    )

    rec_pass = WorkflowStepExecutionRecord(
        step_id="step_search",
        workflow_id=wf.workflow_id,
        execution_id="e_top",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at="2026-11-12T12:00:05Z",
    )
    rep2 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        execution_id="e_top",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={"step_search": rec_pass},
        execution_order=["step_search"],
    )
    engine.execute_workflow.side_effect = [rep1, rep2]

    orchestrator = MultiStrategyOrchestrator(engine=engine, db_url=multi_db)
    result = orchestrator.orchestrate(wf, capability_profile=profile, execution_id="e_top")

    assert result.final_status == WorkflowExecutionOutcome.PASSED.value
    assert len(result.revisions_applied) == 1
    assert result.revisions_applied[0].strategy_applied == StrategyId.SELECTOR_SUBSTITUTION

    # Verify persisted orchestration record
    records = get_workflow_orchestrations_by_execution("e_top", multi_db)
    assert len(records) == 1
    assert records[0].status == OrchestrationStatus.SUCCESS.value


def test_orchestration_fallback_when_first_strategy_rejected(multi_db: str):
    """When the top-ranked strategy candidate is rejected by safety validation, falls back to #2."""
    wf = create_sample_workflow(has_alternative=True)
    profile = create_sample_profile()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_fail = WorkflowStepExecutionRecord(
        step_id="step_search",
        workflow_id=wf.workflow_id,
        execution_id="e_fallback",
        status=WorkflowStepOutcome.FAILED.value,
        action_type="fill",
        action_result={"status": "failed", "error": "Target locator input.search-main not found"},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        execution_id="e_fallback",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": WorkflowStepExecutionRecord(step_id="step_nav", workflow_id=wf.workflow_id, status="passed", execution_id="e_fallback", completed_at="2026-11-12T12:00:00Z"), "step_search": rec_fail},
        execution_order=["step_nav", "step_search"],
    )

    rec_pass = WorkflowStepExecutionRecord(
        step_id="step_search_alt",
        workflow_id=wf.workflow_id,
        execution_id="e_fallback",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at="2026-11-12T12:00:05Z",
    )
    rep2 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        execution_id="e_fallback",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={"step_search_alt": rec_pass},
        execution_order=["step_search_alt"],
    )
    engine.execute_workflow.side_effect = [rep1, rep2]

    planner = MagicMock(spec=AdaptiveWorkflowPlanner)

    # Strategy #1 (Selector Substitution) produces a candidate with invalid DAG (rejected)
    invalid_rev = WorkflowRevision(
        revision_id="rev_invalid_1",
        workflow_id=wf.workflow_id,
        strategy_applied=StrategyId.SELECTOR_SUBSTITUTION,
        revised_workflow=None,  # missing workflow -> rejected
        validation_status="rejected",
        rejection_reasons=["Candidate lacks revised workflow."],
    )
    # Strategy #2 (Alternative Step Fallback) produces a valid candidate
    new_steps = copy.deepcopy(wf.steps)
    alt_revised_wf = SynthesizedWorkflow(
        workflow_id="wf_multi_rev2",
        name="wf_alt",
        description="alt",
        objective="alt",
        category="cat",
        steps=new_steps,
        read_only=True,
    )
    valid_rev = WorkflowRevision(
        revision_id="rev_valid_2",
        workflow_id=wf.workflow_id,
        strategy_applied=StrategyId.ALTERNATIVE_STEP_FALLBACK,
        revised_workflow=alt_revised_wf,
        validation_status="valid",
    )

    planner._propose_selector_substitution.return_value = invalid_rev

    orchestrator = MultiStrategyOrchestrator(engine=engine, planner=planner, db_url=multi_db)
    result = orchestrator.orchestrate(wf, capability_profile=profile, execution_id="e_fallback")

    assert result.final_status == WorkflowExecutionOutcome.PASSED.value
    # Alternative step fallback was adopted after selector substitution was rejected!
    assert len(result.revisions_applied) == 1
    assert result.revisions_applied[0].strategy_applied == StrategyId.ALTERNATIVE_STEP_FALLBACK

    # Verify decision records reflect both attempt 1 (rejected) and attempt 2 (chosen)
    decs = get_workflow_replanning_decisions("e_fallback", multi_db)
    assert len(decs) == 2
    assert decs[0].strategy_chosen == StrategyId.SELECTOR_SUBSTITUTION
    assert decs[0].chosen_revision_id is None  # rejected
    assert decs[1].strategy_chosen == StrategyId.ALTERNATIVE_STEP_FALLBACK
    assert decs[1].chosen_revision_id == result.revisions_applied[0].revision_id  # adopted


def test_orchestration_safe_failure_all_candidates_rejected(multi_db: str):
    """When all candidate strategies are rejected, halts fail-closed with FAILED."""
    wf = create_sample_workflow()
    profile = create_sample_profile()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_fail = WorkflowStepExecutionRecord(
        step_id="step_search",
        workflow_id=wf.workflow_id,
        execution_id="e_all_rej",
        status=WorkflowStepOutcome.FAILED.value,
        action_type="fill",
        action_result={"status": "failed", "error": "Target locator input.search-main not found"},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        execution_id="e_all_rej",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": WorkflowStepExecutionRecord(step_id="step_nav", workflow_id=wf.workflow_id, status="passed", execution_id="e_all_rej", completed_at="2026-11-12T12:00:00Z"), "step_search": rec_fail},
        execution_order=["step_nav", "step_search"],
    )
    engine.execute_workflow.side_effect = [rep1]

    planner = MagicMock(spec=AdaptiveWorkflowPlanner)
    invalid_rev = WorkflowRevision(
        revision_id="rev_rej",
        workflow_id=wf.workflow_id,
        strategy_applied=StrategyId.SELECTOR_SUBSTITUTION,
        revised_workflow=None,
        validation_status="rejected",
    )
    planner._propose_selector_substitution.return_value = invalid_rev

    orchestrator = MultiStrategyOrchestrator(engine=engine, planner=planner, db_url=multi_db)
    result = orchestrator.orchestrate(wf, capability_profile=profile, execution_id="e_all_rej")

    assert result.final_status == WorkflowExecutionOutcome.FAILED.value
    assert "All eligible strategy candidates were rejected" in result.termination_reason


# ===========================================================================
# 4. Safety & Quarantine Invariants
# ===========================================================================

def test_orchestration_quarantine_uncertain_consequential_action(multi_db: str):
    """In-flight consequential action with uncertain dispatch halts orchestration in QUARANTINED."""
    wf = create_sample_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_quar = WorkflowStepExecutionRecord(
        step_id="step_search",
        workflow_id=wf.workflow_id,
        execution_id="e_quar_test",
        status=WorkflowStepOutcome.FAILED.value,
        action_type="submit",
        safety_reason="persistent_mutation",
        action_result={"dispatched": True, "error": "Browser hung after submit"},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        execution_id="e_quar_test",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_search": rec_quar},
        execution_order=["step_search"],
    )
    engine.execute_workflow.return_value = rep1

    orchestrator = MultiStrategyOrchestrator(engine=engine, db_url=multi_db)
    result = orchestrator.orchestrate(wf, execution_id="e_quar_test")

    assert result.final_status == WorkflowExecutionOutcome.BLOCKED.value
    assert "uncertain side effects; orchestration quarantined" in result.termination_reason

    records = get_workflow_orchestrations_by_execution("e_quar_test", multi_db)
    assert len(records) == 1
    assert records[0].status == OrchestrationStatus.QUARANTINED.value


def test_orchestration_rejects_read_only_downgrade(multi_db: str):
    """Read-only workflow cannot adopt a candidate marked non-read-only."""
    wf = create_sample_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)
    orchestrator = MultiStrategyOrchestrator(engine=engine, db_url=multi_db)

    mutating_wf = copy.deepcopy(wf)
    mutating_wf.read_only = False
    mutating_wf.steps["step_search"].read_only_assurance = ReadOnlyAssurance.PERSISTENT_MUTATION.value
    mutating_wf.steps["step_search"].side_effect = SideEffectClassification.PERSISTENT_MUTATION.value

    cand = WorkflowRevision(
        revision_id="rev_downgrade",
        workflow_id=wf.workflow_id,
        strategy_applied=StrategyId.SELECTOR_SUBSTITUTION,
        revised_workflow=mutating_wf,
        validation_status="valid",
    )

    is_valid, errors = orchestrator._validate_candidate_pre_adoption(cand, wf)
    assert is_valid is False
    assert any("Read-only workflow cannot be revised into a mutating workflow" in err for err in errors)


def test_orchestration_rejects_invalid_dag_cycle(multi_db: str):
    """Candidate with cyclic dependency is strictly rejected by DAG validation."""
    wf = create_sample_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)
    orchestrator = MultiStrategyOrchestrator(engine=engine, db_url=multi_db)

    cyclic_wf = copy.deepcopy(wf)
    # Introduce cycle: step_nav depends on step_search
    cyclic_wf.steps["step_nav"].prerequisites = ["step_search"]
    cyclic_wf.steps["step_search"].prerequisites = ["step_nav"]

    cand = WorkflowRevision(
        revision_id="rev_cyclic",
        workflow_id=wf.workflow_id,
        strategy_applied=StrategyId.SELECTOR_SUBSTITUTION,
        revised_workflow=cyclic_wf,
        validation_status="valid",
    )

    is_valid, errors = orchestrator._validate_candidate_pre_adoption(cand, wf)
    assert is_valid is False
    assert any("DAG invalid" in err for err in errors)


# ===========================================================================
# 5. Persistence & API Endpoints Tests
# ===========================================================================

def test_workflow_orchestration_persistence_and_retrieval(multi_db: str):
    """Orchestration record is durably stored and retrieved with JSON fields parsed."""
    rec = WorkflowOrchestrationRecord(
        orchestration_id="orch_test_1",
        execution_id="exec_test_1",
        workflow_id="wf_1",
        current_strategy=StrategyId.SELECTOR_SUBSTITUTION,
        status=OrchestrationStatus.SUCCESS.value,
        candidate_rankings=[{"strategy_id": "selector_substitution", "rank": 1, "score": 0.85}],
        strategy_history=[{"attempt_number": 1, "strategy_id": "selector_substitution", "outcome": "passed"}],
        selected_revisions=["rev_1"],
    )
    save_workflow_orchestration(rec, multi_db)

    fetched = get_workflow_orchestration("orch_test_1", multi_db)
    assert fetched is not None
    assert fetched.orchestration_id == "orch_test_1"
    assert fetched.status == OrchestrationStatus.SUCCESS.value
    assert len(fetched.candidate_rankings) == 1
    assert fetched.candidate_rankings[0]["strategy_id"] == "selector_substitution"

    by_exec = get_workflow_orchestrations_by_execution("exec_test_1", multi_db)
    assert len(by_exec) == 1
    assert by_exec[0].orchestration_id == "orch_test_1"


def test_api_workflow_orchestration_endpoints():
    """FastAPI endpoints for orchestration retrieval return structured JSON."""
    client = TestClient(app)

    # Save test record in default DB
    rec = WorkflowOrchestrationRecord(
        orchestration_id="orch_api_1",
        execution_id="exec_api_1",
        status=OrchestrationStatus.SUCCESS.value,
    )
    save_workflow_orchestration(rec)

    resp = client.get("/api/workflows/orchestrations/orch_api_1")
    assert resp.status_code == 200
    data = resp.json()
    assert data["orchestration_id"] == "orch_api_1"
    assert data["status"] == OrchestrationStatus.SUCCESS.value

    resp_exec = client.get("/api/workflows/executions/exec_api_1/orchestration")
    assert resp_exec.status_code == 200
    data_exec = resp_exec.json()
    assert len(data_exec) >= 1
    assert data_exec[0]["orchestration_id"] == "orch_api_1"


# ===========================================================================
# 6. Controlled End-to-End Multi-Strategy Recovery Demonstration
# ===========================================================================

def test_controlled_end_to_end_multi_strategy_demonstration(multi_db: str):
    """Demonstrate a complete, controlled multi-strategy recovery workflow:

    1. Workflow with navigation -> search input -> assert results.
    2. Primary search input fails with SELECTOR_NOT_FOUND.
    3. MultiStrategyOrchestrator discovers and ranks eligible recovery strategies.
    4. Strategy #1 (Selector Substitution) is proposed; its candidate execution produces a safe failure.
    5. Orchestrator detects safe non-success, records attempt, and falls back to Strategy #2 (Alternative Step Fallback).
    6. Strategy #2 replaces the failing step with the alternative step and reroutes downstream dependencies.
    7. Sub-DAG execution of the revised workflow completes successfully.
    8. Durable database persistence, candidate rankings, and strategy history are fully verified.
    """
    s1 = SynthesizedWorkflowStep(
        step_id="step_nav",
        name="Navigate Home",
        step_type=WorkflowStepType.NAVIGATION.value,
        action=FunctionalAction(action="navigate", selector="https://example.com/home", value="https://example.com/home"),
        side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    s2 = SynthesizedWorkflowStep(
        step_id="step_search",
        name="Search Input",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction(action="fill", selector="input.search-main", value="query"),
        prerequisites=["step_nav"],
        side_effect=SideEffectClassification.EPHEMERAL_UI.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
        alternative_step_ids=["step_search_alt"],
    )
    s2_alt = SynthesizedWorkflowStep(
        step_id="step_search_alt",
        name="Search Input Alt",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction(action="fill", selector="input.search-alt", value="query"),
        prerequisites=["step_nav"],
        side_effect=SideEffectClassification.EPHEMERAL_UI.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    s3 = SynthesizedWorkflowStep(
        step_id="step_assert",
        name="Verify Results",
        step_type=WorkflowStepType.ASSERTION.value,
        action=FunctionalAction(action="assert", selector=".results-container"),
        prerequisites=["step_search"],
        side_effect=SideEffectClassification.NO_INTERACTION.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    steps = {
        "step_nav": s1,
        "step_search": s2,
        "step_search_alt": s2_alt,
        "step_assert": s3,
    }
    wf = SynthesizedWorkflow(
        workflow_id="wf_demo",
        name="Controlled Recovery Workflow",
        description="Demonstrating multi-strategy recovery",
        objective="Search verification",
        category="testing",
        steps=steps,
        read_only=True,
    )
    profile = create_sample_profile()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    # Initial execution: step_nav passed, step_search failed
    rec_nav_pass = WorkflowStepExecutionRecord(
        step_id="step_nav",
        workflow_id=wf.workflow_id,
        execution_id="e_demo_1",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at="2026-11-12T12:00:00Z",
    )
    rec_search_fail = WorkflowStepExecutionRecord(
        step_id="step_search",
        workflow_id=wf.workflow_id,
        execution_id="e_demo_1",
        status=WorkflowStepOutcome.FAILED.value,
        action_type="fill",
        action_result={"status": "failed", "error": "input.search-main not found"},
    )
    rep_initial = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        execution_id="e_demo_1",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": rec_nav_pass, "step_search": rec_search_fail},
        execution_order=["step_nav", "step_search"],
    )

    # Strategy #1 execution: selector substitution also encounters a timeout (safe non-success)
    rec_strat1_fail = WorkflowStepExecutionRecord(
        step_id="step_search",
        workflow_id=wf.workflow_id,
        execution_id="e_demo_1",
        status=WorkflowStepOutcome.FAILED.value,
        action_type="fill",
        action_result={"status": "failed", "error": "input.search-fallback timed out"},
    )
    rep_strat1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        execution_id="e_demo_1",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_search": rec_strat1_fail},
        execution_order=["step_search"],
    )

    # Strategy #2 execution: alternative step fallback succeeds, then downstream assert succeeds!
    rec_strat2_pass = WorkflowStepExecutionRecord(
        step_id="step_search_alt",
        workflow_id=wf.workflow_id,
        execution_id="e_demo_1",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at="2026-11-12T12:00:10Z",
    )
    rec_assert_pass = WorkflowStepExecutionRecord(
        step_id="step_assert",
        workflow_id=wf.workflow_id,
        execution_id="e_demo_1",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at="2026-11-12T12:00:12Z",
    )
    rep_strat2 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        execution_id="e_demo_1",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={"step_search_alt": rec_strat2_pass, "step_assert": rec_assert_pass},
        execution_order=["step_search_alt", "step_assert"],
    )

    # Execution sequence across engine calls:
    # 1. Initial workflow run
    # 2. Strategy 1 (Selector substitution) run -> fails
    # 3. Strategy 2 (Alternative step fallback) run -> succeeds
    engine.execute_workflow.side_effect = [rep_initial, rep_strat1, rep_strat2]

    orchestrator = MultiStrategyOrchestrator(engine=engine, db_url=multi_db)
    result = orchestrator.orchestrate(wf, capability_profile=profile, execution_id="e_demo_1")

    # 1. Final status must be PASSED
    assert result.final_status == WorkflowExecutionOutcome.PASSED.value

    # 2. Revisions applied contains both the first attempted revision and final successful revision
    assert len(result.revisions_applied) == 2
    assert result.revisions_applied[0].strategy_applied == StrategyId.SELECTOR_SUBSTITUTION
    assert result.revisions_applied[1].strategy_applied == StrategyId.ALTERNATIVE_STEP_FALLBACK

    # 3. Completed steps must include step_nav, step_search_alt, step_assert
    assert "step_nav" in result.completed_steps
    assert "step_search_alt" in result.completed_steps
    assert "step_assert" in result.completed_steps

    # 4. Durable SQLite persistence checks
    orch_records = get_workflow_orchestrations_by_execution("e_demo_1", multi_db)
    assert len(orch_records) == 1
    orch_rec = orch_records[0]
    assert orch_rec.status == OrchestrationStatus.SUCCESS.value
    assert orch_rec.final_status == WorkflowExecutionOutcome.PASSED.value

    # 5. Candidate rankings must be durably stored
    assert len(orch_rec.candidate_rankings) >= 2
    rank_strat_ids = [r["strategy_id"] for r in orch_rec.candidate_rankings]
    assert StrategyId.SELECTOR_SUBSTITUTION in rank_strat_ids
    assert StrategyId.ALTERNATIVE_STEP_FALLBACK in rank_strat_ids

    # 6. Strategy history must record all 3 attempts across cycles:
    # Attempt 1: Selector substitution adopted but sub-DAG failed
    # Attempt 2: Dynamic settling proposed but rejected by candidate validation
    # Attempt 3: Alternative step fallback adopted and sub-DAG succeeded
    assert len(orch_rec.strategy_history) == 3
    assert orch_rec.strategy_history[0]["strategy_id"] == StrategyId.SELECTOR_SUBSTITUTION
    assert orch_rec.strategy_history[1]["strategy_id"] == StrategyId.DYNAMIC_SETTLING
    assert orch_rec.strategy_history[1]["validation_status"] == "rejected"
    assert orch_rec.strategy_history[2]["strategy_id"] == StrategyId.ALTERNATIVE_STEP_FALLBACK
    assert orch_rec.strategy_history[2]["validation_status"] == "adopted"

    # 7. Replanning decision records must reflect all 3 strategy decisions
    decs = get_workflow_replanning_decisions("e_demo_1", multi_db)
    assert len(decs) == 3
    assert decs[0].strategy_chosen == StrategyId.SELECTOR_SUBSTITUTION
    assert decs[0].chosen_revision_id == result.revisions_applied[0].revision_id
    assert decs[1].strategy_chosen == StrategyId.DYNAMIC_SETTLING
    assert decs[1].chosen_revision_id is None
    assert decs[2].strategy_chosen == StrategyId.ALTERNATIVE_STEP_FALLBACK
    assert decs[2].chosen_revision_id == result.revisions_applied[1].revision_id

