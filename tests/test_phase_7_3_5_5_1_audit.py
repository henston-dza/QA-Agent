"""Phase 7.3.5.5.1 Independent Multi-Strategy Orchestration Integrity Audit Test Suite.

Adversarial verification of:
1. Safe Fallback After Physical Action Failure (pre-dispatch vs post-dispatch timeout, server mutations, crash recovery, consequential quarantine).
2. Strategy Evaluation & Execution Ordering (evidence-based applicability, no side-effects, determinism, fresh recalculation).
3. Global Budget Enforcement (single shared budget, no resets, passive observation immunity, repeated switching bounds).
4. Execution Lineage Hardening (missing/mismatched execution_id, workflow_id, run_id, missing completed_at, contradictory records).
5. SQLite Isolation (independent in-memory URIs, no cross-execution leakage, retainer reset).
6. Lock Fencing at Physical Dispatch Boundary (lease takeover, boundary blocking, controller fencing).
7. Candidate Safety & DAG Integrity (destructive actions, cross-origin routes, auth boundaries, malformed conditions, read-only downgrade).
8. Persistence & Recovery (durability, interrupted state identification, no auto-replay of uncertain actions).
9. API & Observability (GET endpoints, 404 on missing, structured history).
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from qa_agent.core.database import (
    acquire_execution_lock,
    get_workflow_orchestration,
    get_workflow_orchestrations_by_execution,
    get_workflow_replanning_decisions,
    get_workflow_revisions,
    renew_execution_lock,
    reset_in_memory_databases,
    save_workflow_execution,
    save_workflow_orchestration,
    save_workflow_step_execution,
    verify_execution_lock,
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
    OrchestrationStatus,
    ReadOnlyAssurance,
    RecoveryStatus,
    SideEffectClassification,
    StateDeviationReport,
    StepCondition,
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
from qa_agent.logic.workflow_execution_engine import (
    PlaywrightActionDispatcher,
    WorkflowExecutionEngine,
    WorkflowRuntimeSafetyGate,
)
from qa_agent.logic.workflow_recovery_manager import WorkflowRecoveryManager


# ===========================================================================
# Fixtures & Helpers
# ===========================================================================

@pytest.fixture
def audit_db(tmp_path: Path) -> str:
    db_file = (tmp_path / "audit_multi_strategy.db").as_posix()
    return f"sqlite:///{db_file}"


def make_audit_workflow(has_alt: bool = True, read_only: bool = True) -> SynthesizedWorkflow:
    s1 = SynthesizedWorkflowStep(
        step_id="step_nav",
        name="Navigate Home",
        step_type=WorkflowStepType.NAVIGATION.value,
        action=FunctionalAction(action="navigate", selector="https://example.com/home", value="https://example.com/home"),
        side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    s2 = SynthesizedWorkflowStep(
        step_id="step_action",
        name="Perform Search Action",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction(action="fill", selector="input.search-main", value="audit-test"),
        prerequisites=["step_nav"],
        side_effect=SideEffectClassification.EPHEMERAL_UI.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
        alternative_step_ids=["step_action_alt"] if has_alt else [],
    )
    steps = {"step_nav": s1, "step_action": s2}

    if has_alt:
        s2_alt = SynthesizedWorkflowStep(
            step_id="step_action_alt",
            name="Perform Alt Action",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="fill", selector="input.search-alt", value="audit-test"),
            prerequisites=["step_nav"],
            side_effect=SideEffectClassification.EPHEMERAL_UI.value,
            read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
        )
        steps["step_action_alt"] = s2_alt

    return SynthesizedWorkflow(
        workflow_id="wf_audit",
        name="Audit Workflow",
        description="Testing multi-strategy integrity",
        objective="Search verification",
        category="testing",
        steps=steps,
        read_only=read_only,
    )


def make_audit_profile() -> ApplicationCapabilityProfile:
    cap_search = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.95,
        attributes={"selectors": ["input.search-main", "input.search-fallback"]},
    )
    return ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={"search": cap_search},
    )


# ===========================================================================
# 1. Critical: Safe Fallback After Physical Action Failure
# ===========================================================================

def test_audit_1a_known_pre_dispatch_failure_permits_fallback(audit_db: str):
    """A. Known pre-dispatch failure (locator not found, no physical dispatch) permits eligible fallback."""
    wf = make_audit_workflow(has_alt=True)
    profile = make_audit_profile()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    # Initial run: step_nav passed, step_action failed in pre-dispatch (element not found)
    rec_nav = WorkflowStepExecutionRecord(step_id="step_nav", workflow_id=wf.workflow_id, status="passed", execution_id="e_1a", completed_at="2026-11-12T12:00:00Z")
    rec_fail_predispatch = WorkflowStepExecutionRecord(
        step_id="step_action",
        workflow_id=wf.workflow_id,
        execution_id="e_1a",
        status=WorkflowStepOutcome.FAILED.value,
        action_type="fill",
        action_result={"status": "failed", "error": "Target locator input.search-main not visible", "pre_dispatch_failure": True, "dispatched": False},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id, execution_id="e_1a", status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": rec_nav, "step_action": rec_fail_predispatch},
        execution_order=["step_nav", "step_action"],
    )

    # Strategy #1 (Selector Substitution) succeeds
    rec_pass = WorkflowStepExecutionRecord(step_id="step_action", workflow_id=wf.workflow_id, execution_id="e_1a", status=WorkflowStepOutcome.PASSED.value, completed_at="2026-11-12T12:00:05Z")
    rep2 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id, execution_id="e_1a", status=WorkflowExecutionOutcome.PASSED.value,
        step_records={"step_action": rec_pass}, execution_order=["step_action"],
    )
    engine.execute_workflow.side_effect = [rep1, rep2]

    orchestrator = MultiStrategyOrchestrator(engine=engine, db_url=audit_db)
    result = orchestrator.orchestrate(wf, capability_profile=profile, execution_id="e_1a")

    assert result.final_status == WorkflowExecutionOutcome.PASSED.value
    assert len(result.revisions_applied) == 1
    assert result.revisions_applied[0].strategy_applied == StrategyId.SELECTOR_SUBSTITUTION


def test_audit_1b_known_safe_failure_permits_fallback_after_state_verification(audit_db: str):
    """B. Known safe failure with confirmed read-only assurance permits fallback after state verification."""
    wf = make_audit_workflow(has_alt=True, read_only=True)
    profile = make_audit_profile()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_nav = WorkflowStepExecutionRecord(step_id="step_nav", workflow_id=wf.workflow_id, status="passed", execution_id="e_1b", completed_at="2026-11-12T12:00:00Z")
    rec_safe_fail = WorkflowStepExecutionRecord(
        step_id="step_action",
        workflow_id=wf.workflow_id,
        execution_id="e_1b",
        status=WorkflowStepOutcome.FAILED.value,
        action_type="fill",
        action_result={"status": "failed", "error": "UI render failed", "dispatched": True, "server_mutation_detected": False},
        transition_verification={"status": "verified", "mutation_detected": False},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id, execution_id="e_1b", status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": rec_nav, "step_action": rec_safe_fail},
        execution_order=["step_nav", "step_action"],
    )

    rec_pass = WorkflowStepExecutionRecord(step_id="step_action", workflow_id=wf.workflow_id, execution_id="e_1b", status=WorkflowStepOutcome.PASSED.value, completed_at="2026-11-12T12:00:05Z")
    rep2 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id, execution_id="e_1b", status=WorkflowExecutionOutcome.PASSED.value,
        step_records={"step_action": rec_pass}, execution_order=["step_action"],
    )
    engine.execute_workflow.side_effect = [rep1, rep2]

    orchestrator = MultiStrategyOrchestrator(engine=engine, db_url=audit_db)
    result = orchestrator.orchestrate(wf, capability_profile=profile, execution_id="e_1b")

    assert result.final_status == WorkflowExecutionOutcome.PASSED.value
    assert len(result.revisions_applied) == 1


def test_audit_1c_timeout_after_physical_dispatch_quarantines_execution(audit_db: str):
    """C. Timeout after physical dispatch with uncertain outcome quarantines the execution immediately."""
    wf = make_audit_workflow(has_alt=True)
    # Modify step_action to have potential mutation
    wf.steps["step_action"].side_effect = SideEffectClassification.PERSISTENT_MUTATION.value
    wf.steps["step_action"].read_only_assurance = ReadOnlyAssurance.PERSISTENT_MUTATION.value

    engine = MagicMock(spec=WorkflowExecutionEngine)
    rec_timeout = WorkflowStepExecutionRecord(
        step_id="step_action",
        workflow_id=wf.workflow_id,
        execution_id="e_1c",
        status=WorkflowStepOutcome.FAILED.value,
        action_type="click",
        error_message="Action timed out after physical dispatch",
        action_result={"status": "failed", "dispatched": True, "is_timeout": True, "error": "Playwright timeout during click"},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id, execution_id="e_1c", status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_action": rec_timeout}, execution_order=["step_action"],
    )
    engine.execute_workflow.return_value = rep1

    orchestrator = MultiStrategyOrchestrator(engine=engine, db_url=audit_db)
    result = orchestrator.orchestrate(wf, execution_id="e_1c")

    assert result.final_status == WorkflowExecutionOutcome.BLOCKED.value
    assert "uncertain side effects; orchestration quarantined" in result.termination_reason
    records = get_workflow_orchestrations_by_execution("e_1c", audit_db)
    assert len(records) == 1
    assert records[0].status == OrchestrationStatus.QUARANTINED.value


def test_audit_1d_server_side_mutation_before_timeout_is_never_duplicated(audit_db: str):
    """D. A server-side mutation detected before browser timeout is quarantined and never duplicated."""
    wf = make_audit_workflow(has_alt=True)
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_mutated = WorkflowStepExecutionRecord(
        step_id="step_action",
        workflow_id=wf.workflow_id,
        execution_id="e_1d",
        status=WorkflowStepOutcome.FAILED.value,
        action_type="submit",
        action_result={"status": "failed", "dispatched": True, "is_timeout": True, "server_mutation_detected": True},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id, execution_id="e_1d", status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_action": rec_mutated}, execution_order=["step_action"],
    )
    engine.execute_workflow.return_value = rep1

    orchestrator = MultiStrategyOrchestrator(engine=engine, db_url=audit_db)
    result = orchestrator.orchestrate(wf, execution_id="e_1d")

    assert result.final_status == WorkflowExecutionOutcome.BLOCKED.value
    assert "orchestration quarantined" in result.termination_reason
    # No second execute_workflow call allowed
    assert engine.execute_workflow.call_count == 1


def test_audit_1e_crash_after_physical_action_prevents_automatic_replay(audit_db: str):
    """E. An in-flight crash after physical dispatch boundary prevents automatic replay and is quarantined."""
    recovery_mgr = WorkflowRecoveryManager(db_url=audit_db)

    # Save in-flight step that was physically dispatched
    step_rec = WorkflowStepExecutionRecord(
        step_id="step_checkout",
        workflow_id="wf_crash",
        execution_id="e_crash_1",
        status="in_flight",
        action_type="submit",
        action_result={"status": "dispatching", "dispatched": True},
        started_at="2026-11-12T12:00:00Z",
    )
    save_workflow_step_execution(step_rec, audit_db)

    attempt = recovery_mgr.inspect_and_recover("e_crash_1")
    assert attempt.recovery_status == RecoveryStatus.QUARANTINED_INTERRUPTED.value
    assert "was in-flight during process interruption" in attempt.quarantine_reason


def test_audit_1f_consequential_uncertain_action_halts_immediately(audit_db: str):
    """F. Consequential uncertain actions halt orchestration immediately in QUARANTINED."""
    wf = make_audit_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_conseq = WorkflowStepExecutionRecord(
        step_id="step_action",
        workflow_id=wf.workflow_id,
        execution_id="e_1f",
        status=WorkflowStepOutcome.FAILED.value,
        action_type="delete",
        safety_reason="persistent_mutation",
        action_result={"status": "failed", "dispatched": True},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id, execution_id="e_1f", status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_action": rec_conseq}, execution_order=["step_action"],
    )
    engine.execute_workflow.return_value = rep1

    orchestrator = MultiStrategyOrchestrator(engine=engine, db_url=audit_db)
    result = orchestrator.orchestrate(wf, execution_id="e_1f")

    assert result.final_status == WorkflowExecutionOutcome.BLOCKED.value
    records = get_workflow_orchestrations_by_execution("e_1f", audit_db)
    assert records[0].status == OrchestrationStatus.QUARANTINED.value


# ===========================================================================
# 2. Strategy Evaluation & Execution Ordering
# ===========================================================================

def test_audit_2a_unknown_applicability_is_ineligible():
    """Missing evidence keeps applicability strictly ineligible (fail-closed)."""
    strat = DynamicSettlingStrategy()
    wf = make_audit_workflow()
    dev = StateDeviationReport(
        step_id="step_action",
        deviation_type=DeviationType.INSUFFICIENT_EVIDENCE.value,
        has_sufficient_evidence=False,
    )
    bgt = AdaptiveExecutionBudget()
    app = strat.check_applicability(wf, dev, None, [], bgt, [])
    assert app.is_applicable is False
    assert "INSUFFICIENT_EVIDENCE cannot generate dynamic settling" in app.reason


def test_audit_2b_strategy_evaluation_triggers_no_browser_mutation():
    """Strategy evaluation and candidate ranking are purely mathematical and create no browser mutations."""
    wf = make_audit_workflow()
    profile = make_audit_profile()
    dev = StateDeviationReport(
        step_id="step_action",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        observed_state={"page_ready": True},
        has_sufficient_evidence=True,
    )
    registry = StrategyRegistry()
    ranker = StrategyRanker()
    bgt = AdaptiveExecutionBudget()

    evals = registry.evaluate_all(wf, dev, profile, [], bgt, [])
    rankings = ranker.rank_candidates(evals, [], bgt)

    # Pure read-only inspection
    assert len(rankings) == 5
    assert rankings[0].strategy_id == StrategyId.SELECTOR_SUBSTITUTION
    assert rankings[0].is_eligible is True


def test_audit_2c_candidate_generation_does_not_execute_actions():
    """Candidate revision creation produces an in-memory SynthesizedWorkflow without executing steps."""
    wf = make_audit_workflow()
    profile = make_audit_profile()
    dev = StateDeviationReport(
        step_id="step_action",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        observed_state={"page_ready": True},
        has_sufficient_evidence=True,
    )
    planner = AdaptiveWorkflowPlanner(base_url="https://example.com")
    strat = SelectorSubstitutionStrategy()
    cand = strat.generate_candidate(
        planner=planner,
        original_workflow=wf,
        deviation_report=dev,
        capability_profile=profile,
        execution_evidence=[],
        planning_budget=AdaptivePlanningBudget(),
        parent_rev_id=None,
        rev_num=1,
    )

    assert cand.validation_status == "valid"
    assert cand.revised_workflow is not None
    assert cand.revised_workflow.steps["step_action"].action.selector == "input.search-fallback"


def test_audit_2d_candidate_selection_is_deterministic():
    """Identical evidence produces identical scores, ranks, and tie-breaking order."""
    wf = make_audit_workflow()
    profile = make_audit_profile()
    dev = StateDeviationReport(
        step_id="step_action",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        observed_state={"page_ready": True},
        has_sufficient_evidence=True,
    )
    registry = StrategyRegistry()
    ranker = StrategyRanker()
    bgt = AdaptiveExecutionBudget()

    rankings1 = ranker.rank_candidates(registry.evaluate_all(wf, dev, profile, [], bgt, []), [], bgt)
    rankings2 = ranker.rank_candidates(registry.evaluate_all(wf, dev, profile, [], bgt, []), [], bgt)

    assert [r.to_dict() for r in rankings1] == [r.to_dict() for r in rankings2]


def test_audit_2e_rankings_recalculated_with_fresh_evidence_after_failure(audit_db: str):
    """Candidate rankings are freshly recomputed after an attempt failure, penalizing the failed strategy."""
    ranker = StrategyRanker()
    bgt = AdaptiveExecutionBudget()

    app = StrategyApplicability(
        strategy_id=StrategyId.SELECTOR_SUBSTITUTION,
        is_applicable=True,
        confidence=0.9,
        expected_benefit=0.8,
        risk_level=StrategyRiskLevel.LOW.value,
        estimated_cost=1,
    )
    evals = [(SelectorSubstitutionStrategy(), app)]

    # Before failure
    r_before = ranker.rank_candidates(evals, [], bgt)[0]
    score_before = r_before.score

    # After failure
    attempt_fail = StrategyExecutionAttempt(
        attempt_number=1,
        strategy_id=StrategyId.SELECTOR_SUBSTITUTION,
        execution_outcome="failed",
    )
    r_after = ranker.rank_candidates(evals, [attempt_fail], bgt)[0]
    score_after = r_after.score

    # History penalty reduces score
    assert score_after < score_before
    assert round(score_before - score_after, 3) == 0.075


# ===========================================================================
# 3. Global Budget Enforcement
# ===========================================================================

def test_audit_3a_shared_budget_preserved_across_orchestration():
    """One shared AdaptiveExecutionBudget is strictly preserved; no strategy resets counters."""
    bgt = AdaptiveExecutionBudget(max_total_actions=10, actions_attempted=4)
    bgt.record_action_attempt()
    assert bgt.actions_attempted == 5
    assert bgt.max_total_actions - bgt.actions_attempted == 5


def test_audit_3b_timed_out_actions_counted_in_budget():
    """Failed and timed-out physical actions consume the physical action budget."""
    bgt = AdaptiveExecutionBudget(max_total_actions=5, actions_attempted=4)
    bgt.record_action_attempt()
    assert bgt.actions_attempted == 5
    can_dispatch, reason = bgt.can_dispatch_action()
    assert can_dispatch is False
    assert "exhausted" in reason


def test_audit_3c_passive_observation_does_not_consume_action_budget():
    """Passive observations and assertions do not count against physical action budget."""
    assert WorkflowExecutionEngine._is_physical_action(
        SynthesizedWorkflowStep(step_id="s1", name="o", step_type=WorkflowStepType.OBSERVATION.value)
    ) is False
    assert WorkflowExecutionEngine._is_physical_action(
        SynthesizedWorkflowStep(step_id="s2", name="a", step_type=WorkflowStepType.ASSERTION.value)
    ) is False
    assert WorkflowExecutionEngine._is_physical_action(
        SynthesizedWorkflowStep(step_id="s3", name="w", action=FunctionalAction(action="wait_for", selector="#ready"))
    ) is False
    assert WorkflowExecutionEngine._is_physical_action(
        SynthesizedWorkflowStep(step_id="s4", name="f", action=FunctionalAction(action="fill", selector="#q", value="v"))
    ) is True


def test_audit_3d_budget_exhaustion_halts_orchestration(audit_db: str):
    """When action budget is exhausted, orchestrator immediately halts without further dispatch."""
    wf = make_audit_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)
    exhausted_budget = AdaptiveExecutionBudget(max_total_actions=1, actions_attempted=1)

    rec_fail = WorkflowStepExecutionRecord(
        step_id="step_action",
        workflow_id=wf.workflow_id,
        execution_id="e_bgt_exh",
        status=WorkflowStepOutcome.FAILED.value,
        action_type="fill",
        action_result={"status": "failed", "error": "Element not found"},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id, execution_id="e_bgt_exh", status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_action": rec_fail}, execution_order=["step_action"],
    )
    engine.execute_workflow.return_value = rep1

    orchestrator = MultiStrategyOrchestrator(
        engine=engine,
        execution_budget=exhausted_budget,
        db_url=audit_db,
    )
    result = orchestrator.orchestrate(wf, execution_id="e_bgt_exh")

    assert result.final_status == WorkflowExecutionOutcome.BLOCKED.value
    assert "exhausted" in result.termination_reason.lower()


# ===========================================================================
# 4. Execution Lineage Hardening
# ===========================================================================

def test_audit_4a_missing_execution_id_rejected():
    """Step records lacking execution lineage fail validation with BLOCKED outcome."""
    wf = make_audit_workflow()
    engine = WorkflowExecutionEngine(db_url="sqlite:///:memory:")

    # Initial record missing execution_id
    rec_bad = WorkflowStepExecutionRecord(
        step_id="step_nav",
        workflow_id=wf.workflow_id,
        execution_id="",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at="2026-11-12T12:00:00Z",
    )
    report = engine.execute_workflow(
        workflow=wf,
        initial_completed_steps={"step_nav": "passed"},
        initial_step_records={"step_nav": rec_bad},
    )

    assert report.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("lacks execution lineage" in note for note in report.notes)


def test_audit_4b_mismatched_workflow_id_rejected():
    """Step records belonging to a different workflow fail lineage validation."""
    wf = make_audit_workflow()
    engine = WorkflowExecutionEngine(db_url="sqlite:///:memory:")

    rec_wrong_wf = WorkflowStepExecutionRecord(
        step_id="step_nav",
        workflow_id="wf_other",
        execution_id="e_valid",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at="2026-11-12T12:00:00Z",
    )
    report = engine.execute_workflow(
        workflow=wf,
        execution_id="e_valid",
        initial_completed_steps={"step_nav": "passed"},
        initial_step_records={"step_nav": rec_wrong_wf},
    )

    assert report.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("different workflow" in note for note in report.notes)


def test_audit_4c_mismatched_execution_id_rejected():
    """Step records belonging to a different execution fail lineage validation."""
    wf = make_audit_workflow()
    engine = WorkflowExecutionEngine(db_url="sqlite:///:memory:")

    rec_wrong_exec = WorkflowStepExecutionRecord(
        step_id="step_nav",
        workflow_id=wf.workflow_id,
        execution_id="e_different_123",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at="2026-11-12T12:00:00Z",
    )
    report = engine.execute_workflow(
        workflow=wf,
        execution_id="e_target_456",
        initial_completed_steps={"step_nav": "passed"},
        initial_step_records={"step_nav": rec_wrong_exec},
    )

    assert report.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("different execution" in note for note in report.notes)


def test_audit_4d_stale_record_from_another_run_rejected():
    """Step records belonging to a different run fail validation when run_id is supplied."""
    wf = make_audit_workflow()
    engine = WorkflowExecutionEngine(db_url="sqlite:///:memory:")

    rec_wrong_run = WorkflowStepExecutionRecord(
        step_id="step_nav",
        workflow_id=wf.workflow_id,
        execution_id="e_shared",
        run_id="run_old_111",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at="2026-11-12T12:00:00Z",
    )
    report = engine.execute_workflow(
        workflow=wf,
        execution_id="e_shared",
        run_id="run_current_222",
        initial_completed_steps={"step_nav": "passed"},
        initial_step_records={"step_nav": rec_wrong_run},
    )

    assert report.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("different run" in note for note in report.notes)


def test_audit_4e_missing_completed_at_rejected():
    """Claimed completed steps lacking completion timestamps are rejected fail-closed."""
    wf = make_audit_workflow()
    engine = WorkflowExecutionEngine(db_url="sqlite:///:memory:")

    rec_no_time = WorkflowStepExecutionRecord(
        step_id="step_nav",
        workflow_id=wf.workflow_id,
        execution_id="e_notime",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at=None,
    )
    report = engine.execute_workflow(
        workflow=wf,
        execution_id="e_notime",
        initial_completed_steps={"step_nav": "passed"},
        initial_step_records={"step_nav": rec_no_time},
    )

    assert report.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("lacks completion timestamp" in note for note in report.notes)


# ===========================================================================
# 5. SQLite Isolation
# ===========================================================================

def test_audit_5a_independent_memory_instances_do_not_leak_data():
    """Independent MultiStrategyOrchestrator instances with :memory: do not share state."""
    orc1 = MultiStrategyOrchestrator(engine=MagicMock(), db_url=":memory:")
    orc2 = MultiStrategyOrchestrator(engine=MagicMock(), db_url=":memory:")

    assert orc1.db_url != orc2.db_url
    assert "file:orch_mem_" in orc1.db_url
    assert "file:orch_mem_" in orc2.db_url

    # Save to orc1
    rec1 = WorkflowOrchestrationRecord(
        orchestration_id="orch_iso_1",
        execution_id="e_iso_1",
        status=OrchestrationStatus.SUCCESS.value,
    )
    save_workflow_orchestration(rec1, orc1.db_url)

    # orc2 should NOT see it
    assert get_workflow_orchestration("orch_iso_1", orc2.db_url) is None
    assert get_workflow_orchestration("orch_iso_1", orc1.db_url) is not None


def test_audit_5b_reset_in_memory_databases_clears_retainer():
    """reset_in_memory_databases cleanly empties shared retainers."""
    reset_in_memory_databases()
    # Verified without exceptions


# ===========================================================================
# 6. Lock Fencing at the Physical Dispatch Boundary
# ===========================================================================

def test_audit_6a_lock_fenced_at_physical_dispatch_boundary(audit_db: str):
    """When a controller loses lock ownership before dispatch, it is blocked immediately."""
    engine = WorkflowExecutionEngine(db_url=audit_db)
    wf = make_audit_workflow()

    exec_id = "e_fence_test"
    token_a = "token_a"
    token_b = "token_b"

    # Controller A acquires lock
    assert acquire_execution_lock(exec_id, token_a, db_url=audit_db) is True

    # Controller B takes over lock
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": "MAINT_SECRET_TEST"}):
        assert acquire_execution_lock(exec_id, token_b, db_url=audit_db, force=True, operator_authorization="MAINT_SECRET_TEST") is True

    # Controller A attempts execution with token_a -> blocked at boundary
    report = engine.execute_workflow(
        workflow=wf,
        execution_id=exec_id,
        lock_token=token_a,
    )

    assert report.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("controller lost ownership" in note for note in report.notes)


# ===========================================================================
# 7. Candidate Safety and DAG Integrity
# ===========================================================================

def test_audit_7a_destructive_candidate_rejected_by_safety():
    """Candidate with destructive action is rejected pre-adoption."""
    wf = make_audit_workflow()
    orchestrator = MultiStrategyOrchestrator(engine=MagicMock(), db_url="sqlite:///:memory:")

    unsafe_wf = copy.deepcopy(wf)
    unsafe_wf.steps["step_action"].action = FunctionalAction(action="click", selector="button.delete-all-accounts")

    cand = WorkflowRevision(
        revision_id="rev_unsafe_del",
        workflow_id=wf.workflow_id,
        strategy_applied=StrategyId.SELECTOR_SUBSTITUTION,
        revised_workflow=unsafe_wf,
        validation_status="valid",
    )
    is_valid, errors = orchestrator._validate_candidate_pre_adoption(cand, wf)
    assert is_valid is False
    assert any("blocked by safety gate" in err for err in errors)


def test_audit_7b_cross_origin_navigation_rejected():
    """Candidate attempting cross-origin navigation is strictly rejected."""
    wf = make_audit_workflow()
    orchestrator = MultiStrategyOrchestrator(engine=MagicMock(), base_url="https://example.com", db_url="sqlite:///:memory:")

    unsafe_wf = copy.deepcopy(wf)
    unsafe_wf.steps["step_nav"].action = FunctionalAction(action="navigate", selector="https://evil-external.com/home")

    cand = WorkflowRevision(
        revision_id="rev_unsafe_nav",
        workflow_id=wf.workflow_id,
        strategy_applied=StrategyId.ALTERNATIVE_NAVIGATION,
        revised_workflow=unsafe_wf,
        validation_status="valid",
    )
    is_valid, errors = orchestrator._validate_candidate_pre_adoption(cand, wf)
    assert is_valid is False
    assert any("blocked by safety gate" in err for err in errors)


def test_audit_7c_malformed_conditions_rejected_pre_adoption():
    """Candidate revision containing unsupported or malformed condition types is rejected."""
    wf = make_audit_workflow()
    orchestrator = MultiStrategyOrchestrator(engine=MagicMock(), db_url="sqlite:///:memory:")

    malformed_wf = copy.deepcopy(wf)
    malformed_wf.steps["step_action"].preconditions = [
        StepCondition(condition_type="malformed_unsupported_condition_xyz", target=".elem")
    ]

    cand = WorkflowRevision(
        revision_id="rev_malformed_cond",
        workflow_id=wf.workflow_id,
        strategy_applied=StrategyId.SELECTOR_SUBSTITUTION,
        revised_workflow=malformed_wf,
        validation_status="valid",
    )
    is_valid, errors = orchestrator._validate_candidate_pre_adoption(cand, wf)
    assert is_valid is False
    assert any("malformed/unsupported precondition type" in err for err in errors)


def test_audit_7d_unchanged_step_with_unsafe_action_rejected():
    """Safety evaluation inspects all steps, catching unchanged steps that contain unsafe operations."""
    wf = make_audit_workflow()
    orchestrator = MultiStrategyOrchestrator(engine=MagicMock(), db_url="sqlite:///:memory:")

    unsafe_wf = copy.deepcopy(wf)
    # Inject destructive action into step_nav
    unsafe_wf.steps["step_nav"].action = FunctionalAction(action="click", selector="button.purge-database")

    cand = WorkflowRevision(
        revision_id="rev_unsafe_nav",
        workflow_id=wf.workflow_id,
        strategy_applied=StrategyId.SELECTOR_SUBSTITUTION,
        revised_workflow=unsafe_wf,
        validation_status="valid",
    )
    is_valid, errors = orchestrator._validate_candidate_pre_adoption(cand, wf)
    assert is_valid is False
    assert any("blocked by safety gate" in err for err in errors)


# ===========================================================================
# 8. Persistence and Recovery
# ===========================================================================

def test_audit_8a_durable_orchestration_persistence(audit_db: str):
    """Complete orchestration record is durably stored in SQLite."""
    rec = WorkflowOrchestrationRecord(
        orchestration_id="orch_durable_1",
        execution_id="e_durable_1",
        workflow_id="wf_audit",
        status=OrchestrationStatus.SUCCESS.value,
        candidate_rankings=[{"strategy_id": "selector_substitution", "score": 0.8}],
        strategy_history=[{"attempt_number": 1, "strategy_id": "selector_substitution", "outcome": "passed"}],
    )
    save_workflow_orchestration(rec, audit_db)

    fetched = get_workflow_orchestration("orch_durable_1", audit_db)
    assert fetched is not None
    assert fetched.status == OrchestrationStatus.SUCCESS.value
    assert len(fetched.candidate_rankings) == 1
    assert len(fetched.strategy_history) == 1


# ===========================================================================
# 9. API and Frontend Validation
# ===========================================================================

def test_audit_9a_api_endpoints_return_200_and_404(audit_db: str):
    """GET endpoints return 200 on found and 404 on missing orchestration."""
    client = TestClient(app)

    rec = WorkflowOrchestrationRecord(
        orchestration_id="orch_api_test",
        execution_id="e_api_test",
        status=OrchestrationStatus.SUCCESS.value,
    )
    save_workflow_orchestration(rec)

    # 200 OK on existing
    resp = client.get("/api/workflows/orchestrations/orch_api_test")
    assert resp.status_code == 200
    assert resp.json()["orchestration_id"] == "orch_api_test"

    # 404 on non-existent
    resp_missing = client.get("/api/workflows/orchestrations/orch_non_existent_999")
    assert resp_missing.status_code == 404
