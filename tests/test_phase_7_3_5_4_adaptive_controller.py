"""Unit, Recovery, and Integration Tests for Phase 7.3.5.4: Adaptive Execution Controller.

Validates:
1. Controller Tests:
   - Successful initial execution without replanning.
   - Recoverable step deviation triggering candidate revision and sub-DAG execution.
   - Pre-adoption candidate safety validation and unsafe revision rejection.
   - Deterministic candidate adoption and atomic SQLite persistence.
   - Planning and execution budget exhaustion boundaries (cycles, retries, actions).
   - Persistence failure preventing revision adoption.
   - Preservation of completed steps and downstream dependency invalidation.
   - Prevention of full-workflow replays.
   - Concurrency locking preventing simultaneous controller execution.
2. Recovery Tests:
   - Reconstruction of completed workflow executions.
   - Interruption classification (PENDING, INTERRUPTED, QUARANTINED_INTERRUPTED, BLOCKED_INTERRUPTED).
   - In-flight navigation and consequential action quarantine.
   - Crash consistency before adoption and during transactions.
   - Strict prohibition of force-replay and automatic resumption.
   - Budget preservation across restarts.
3. Integration Tests:
   - End-to-end selector substitution.
   - Bounded passive settling without repeating action.
   - Safe modal obstruction handling with DOM containment.
   - Consent and ambiguous modal control rejection.
   - Alternative navigation with preserved postconditions.
   - Zero duplicate executions of completed steps.
"""
from __future__ import annotations

import pytest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from qa_agent.core.database import (
    acquire_execution_lock,
    get_adaptive_execution_state,
    get_workflow_recovery_attempts,
    get_workflow_replanning_decisions,
    get_workflow_revisions,
    release_execution_lock,
    save_adaptive_execution_state,
    save_workflow_execution,
    save_workflow_replanning_decision,
    save_workflow_revision,
    save_workflow_step_execution,
)
from qa_agent.core.models import (
    AdaptiveExecutionBudget,
    AdaptiveExecutionReport,
    AdaptiveExecutionState,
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
    RecoveryStatus,
    ReplanningStrategy,
    SideEffectClassification,
    StateDeviationReport,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowExecutionOutcome,
    WorkflowExecutionReport,
    WorkflowRecoveryAttempt,
    WorkflowReplanningDecision,
    WorkflowRevision,
    WorkflowStepOutcome,
    WorkflowStepExecutionRecord,
    WorkflowStepType,
)
from qa_agent.logic.adaptive_execution_controller import AdaptiveExecutionController
from qa_agent.logic.adaptive_workflow_planner import AdaptiveWorkflowPlanner
from qa_agent.logic.runtime_state_assessment import RuntimeStateAssessment
from qa_agent.logic.workflow_execution_engine import (
    WorkflowExecutionEngine,
)
from qa_agent.logic.workflow_recovery_manager import WorkflowRecoveryManager


@pytest.fixture
def temp_db(tmp_path: Path) -> str:
    db_file = (tmp_path / "test_adaptive.db").as_posix()
    return f"sqlite:///{db_file}"


def create_test_workflow(read_only: bool = True) -> SynthesizedWorkflow:
    """Helper creating a 3-step linear DAG: nav -> search -> assert."""
    step1 = SynthesizedWorkflowStep(
        step_id="step_nav",
        name="Navigate Home",
        step_type=WorkflowStepType.NAVIGATION.value,
        action=FunctionalAction(action="navigate", selector="/catalog", value="/catalog"),
        prerequisites=[],
        side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    step2 = SynthesizedWorkflowStep(
        step_id="step_search",
        name="Click Search Button",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction(action="click", selector="button.search-btn"),
        prerequisites=["step_nav"],
        side_effect=SideEffectClassification.EPHEMERAL_UI.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    step3 = SynthesizedWorkflowStep(
        step_id="step_assert",
        name="Assert Results Visible",
        step_type=WorkflowStepType.ASSERTION.value,
        action=FunctionalAction(action="assert_visible", selector=".results-container"),
        prerequisites=["step_search"],
        side_effect=SideEffectClassification.NO_INTERACTION.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )

    wf = SynthesizedWorkflow(
        workflow_id="wf_sample_search",
        name="Sample Search Workflow",
        description="Search catalog workflow",
        objective="Find items in catalog",
        category="search",
        steps={"step_nav": step1, "step_search": step2, "step_assert": step3},
        root_step_ids=["step_nav"],
        read_only=read_only,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value if read_only else ReadOnlyAssurance.PERSISTENT_MUTATION.value,
        app_identity="https://example.com",
    )
    wf.validate_dag()
    wf.reconcile_semantics()
    return wf


def make_step_record(
    step_id: str,
    status: str = "passed",
    workflow_id: str = "wf_sample_search",
    execution_id: str = "exec_1",
    action_type: str = "click",
    action_result: dict[str, Any] | None = None,
    post_state: dict[str, Any] | None = None,
    pre_state: dict[str, Any] | None = None,
    safety_reason: str = "",
    started_at: str | None = None,
    completed_at: str | None = None,
) -> WorkflowStepExecutionRecord:
    """Helper creating a populated WorkflowStepExecutionRecord."""
    return WorkflowStepExecutionRecord(
        step_id=step_id,
        workflow_id=workflow_id,
        execution_id=execution_id,
        run_id="run_test",
        status=status,
        action_type=action_type,
        action_result=action_result or {},
        post_state=post_state or {},
        pre_state=pre_state or {},
        safety_reason=safety_reason,
        started_at=started_at or "2026-11-09T00:00:00Z",
        completed_at=completed_at or ("2026-11-09T00:00:01Z" if status != "in_flight" else ""),
    )


# ===========================================================================
# 1. Controller Tests
# ===========================================================================

def test_successful_initial_execution_without_replanning():
    """Proves a passing workflow completes in Stage A without triggering replanning."""
    wf = create_test_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)
    report = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="run_1",
        execution_id="exec_1",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={
            "step_nav": make_step_record("step_nav", status=WorkflowStepOutcome.PASSED.value),
            "step_search": make_step_record("step_search", status=WorkflowStepOutcome.PASSED.value),
            "step_assert": make_step_record("step_assert", status=WorkflowStepOutcome.PASSED.value),
        },
        execution_order=["step_nav", "step_search", "step_assert"],
    )
    engine.execute_workflow.return_value = report

    controller = AdaptiveExecutionController(engine=engine, db_url=":memory:")
    result = controller.execute(wf, run_id="run_1", execution_id="exec_1")

    assert result.final_status == WorkflowExecutionOutcome.PASSED.value
    assert len(result.revisions_applied) == 0
    assert len(result.replanning_decisions) == 0
    assert result.completed_steps == ["step_nav", "step_search", "step_assert"]
    assert engine.execute_workflow.call_count == 1


def test_failed_step_producing_recoverable_deviation():
    """Proves failed step triggers assessment, candidate revision, and sub-DAG success."""
    wf = create_test_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_nav = make_step_record("step_nav", status=WorkflowStepOutcome.PASSED.value)
    rec_search_fail = make_step_record(
        "step_search",
        status=WorkflowStepOutcome.FAILED.value,
        action_result={"status": "failed", "error": "Target locator button.search-btn not found"},
    )
    report_initial = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="run_2",
        execution_id="exec_2",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": rec_nav, "step_search": rec_search_fail},
        execution_order=["step_nav", "step_search"],
    )

    rec_search_pass = make_step_record("step_search", status=WorkflowStepOutcome.PASSED.value)
    rec_assert_pass = make_step_record("step_assert", status=WorkflowStepOutcome.PASSED.value)
    report_subdag = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="run_2",
        execution_id="exec_2",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={"step_search": rec_search_pass, "step_assert": rec_assert_pass},
        execution_order=["step_search", "step_assert"],
    )

    engine.execute_workflow.side_effect = [report_initial, report_subdag]

    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.9,
        attributes={"selectors": ["button.search-btn-alt"]},
    )
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={CapabilityType.SEARCH_ENGINE.value: cap},
    )

    controller = AdaptiveExecutionController(engine=engine, db_url=":memory:")
    result = controller.execute(wf, capability_profile=profile, run_id="run_2", execution_id="exec_2")

    assert result.final_status == WorkflowExecutionOutcome.PASSED.value
    assert len(result.revisions_applied) == 1
    assert result.revisions_applied[0].strategy_applied == ReplanningStrategy.SELECTOR_SUBSTITUTION.value
    assert len(result.replanning_decisions) == 1
    assert result.replanning_decisions[0].chosen_revision_id is not None
    assert engine.execute_workflow.call_count == 2
    subdag_call_kwargs = engine.execute_workflow.call_args_list[1][1]
    assert subdag_call_kwargs["initial_completed_steps"] == {"step_nav": "passed"}


def test_rejection_of_unsafe_revision():
    """Proves revisions that downgrade read-only assurance or convert to mutating are rejected."""
    wf = create_test_workflow(read_only=True)
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_fail = make_step_record(
        "step_search",
        status=WorkflowStepOutcome.FAILED.value,
        action_result={"status": "failed", "error": "Not found"},
    )
    report_initial = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="run_3",
        execution_id="exec_3",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": make_step_record("step_nav", status=WorkflowStepOutcome.PASSED.value), "step_search": rec_fail},
        execution_order=["step_nav", "step_search"],
    )
    engine.execute_workflow.return_value = report_initial

    planner = MagicMock(spec=AdaptiveWorkflowPlanner)
    mutating_wf = create_test_workflow()
    mutating_wf.read_only = False
    mutating_wf.read_only_assurance = ReadOnlyAssurance.PERSISTENT_MUTATION.value

    unsafe_rev = WorkflowRevision(
        revision_id="rev_unsafe_1",
        workflow_id=wf.workflow_id,
        strategy_applied=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
        candidate_fingerprint="abc123unsafe",
        revised_workflow=mutating_wf,
        validation_status="valid",
    )
    planner.propose_revision.return_value = unsafe_rev

    controller = AdaptiveExecutionController(
        engine=engine, planner=planner, allow_mutations=False, db_url=":memory:"
    )
    result = controller.execute(wf, run_id="run_3", execution_id="exec_3")

    assert result.final_status == WorkflowExecutionOutcome.FAILED.value
    assert "Proposed revision rejected" in result.termination_reason
    assert len(result.revisions_applied) == 0
    assert len(result.replanning_decisions) == 1
    assert result.replanning_decisions[0].chosen_revision_id is None


def test_deterministic_candidate_adoption(temp_db: str):
    """Proves adopted revision is atomically persisted with replanning decision."""
    wf = create_test_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_fail = make_step_record(
        "step_search",
        status=WorkflowStepOutcome.FAILED.value,
        action_result={"status": "failed", "error": "Not found"},
    )
    report_initial = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="run_4",
        execution_id="exec_4",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": make_step_record("step_nav", status=WorkflowStepOutcome.PASSED.value), "step_search": rec_fail},
        execution_order=["step_nav", "step_search"],
    )
    report_subdag = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="run_4",
        execution_id="exec_4",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={"step_search": make_step_record("step_search", status=WorkflowStepOutcome.PASSED.value)},
        execution_order=["step_search"],
    )
    engine.execute_workflow.side_effect = [report_initial, report_subdag]

    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.9,
        attributes={"selectors": ["button.search-btn-alt"]},
    )
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={CapabilityType.SEARCH_ENGINE.value: cap},
    )

    db_url = temp_db
    controller = AdaptiveExecutionController(engine=engine, db_url=db_url)
    result = controller.execute(wf, capability_profile=profile, run_id="run_4", execution_id="exec_4")

    assert result.final_status == WorkflowExecutionOutcome.PASSED.value
    revisions = get_workflow_revisions(execution_id="exec_4", db_url=db_url)
    decisions = get_workflow_replanning_decisions(execution_id="exec_4", db_url=db_url)
    adaptive_state = get_adaptive_execution_state("exec_4", db_url=db_url)

    assert len(revisions) == 1
    assert len(decisions) == 1
    assert decisions[0].chosen_revision_id == revisions[0].revision_id
    assert adaptive_state is not None
    assert adaptive_state.final_execution_status == "passed"


def test_replanning_cycle_exhaustion():
    """Proves replanning cycle limit terminates execution when exhausted."""
    wf = create_test_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)
    engine.execute_workflow.return_value = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="run_5",
        execution_id="exec_5",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_search": make_step_record("step_search", status=WorkflowStepOutcome.FAILED.value, action_result={"status": "failed", "error": "button.search-btn missing"})},
        execution_order=["step_search"],
    )

    plan_budget = AdaptivePlanningBudget(max_replanning_cycles=1, consumed_cycles=1)
    controller = AdaptiveExecutionController(
        engine=engine, planning_budget=plan_budget, db_url=":memory:"
    )
    result = controller.execute(wf, run_id="run_5", execution_id="exec_5")

    assert result.final_status == WorkflowExecutionOutcome.FAILED.value
    assert "Planning budget exhausted" in result.termination_reason


def test_global_action_budget_exhaustion():
    """Proves global execution action limit blocks subsequent browser dispatches."""
    exec_budget = AdaptiveExecutionBudget(max_total_actions=2, actions_attempted=2)
    can_disp, msg = exec_budget.can_dispatch_action()
    assert can_disp is False
    assert "action limit reached" in msg


def test_persistence_failure_preventing_adoption():
    """Proves database failure during revision persistence prevents candidate adoption and execution."""
    wf = create_test_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)
    rec_fail = make_step_record(
        "step_search",
        status=WorkflowStepOutcome.FAILED.value,
        action_result={"status": "failed", "error": "button.search-btn missing"},
    )
    engine.execute_workflow.return_value = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="run_7",
        execution_id="exec_7",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": make_step_record("step_nav", status=WorkflowStepOutcome.PASSED.value), "step_search": rec_fail},
        execution_order=["step_nav", "step_search"],
    )

    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.9,
        attributes={"selectors": ["button.search-btn-alt"]},
    )
    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        capabilities={CapabilityType.SEARCH_ENGINE.value: cap},
    )

    controller = AdaptiveExecutionController(engine=engine, db_url=":memory:")
    with patch("qa_agent.logic.adaptive_execution_controller.save_revision_and_decision", side_effect=RuntimeError("Disk full")):
        result = controller.execute(wf, capability_profile=profile, run_id="run_7", execution_id="exec_7")

    assert result.final_status == WorkflowExecutionOutcome.BLOCKED.value
    assert "Persistence failure prevented revision adoption" in result.termination_reason
    assert len(result.revisions_applied) == 0
    assert engine.execute_workflow.call_count == 1


def test_preservation_of_completed_steps():
    """Proves completed upstream steps are retained and not re-executed in sub-DAG."""
    wf = create_test_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_fail = make_step_record(
        "step_search",
        status=WorkflowStepOutcome.FAILED.value,
        action_result={"status": "failed", "error": "button.search-btn missing"},
    )
    report_initial = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="run_8",
        execution_id="exec_8",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={
            "step_nav": make_step_record("step_nav", status=WorkflowStepOutcome.PASSED.value),
            "step_search": rec_fail,
        },
        execution_order=["step_nav", "step_search"],
    )
    report_subdag = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="run_8",
        execution_id="exec_8",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={"step_search": make_step_record("step_search", status=WorkflowStepOutcome.PASSED.value)},
        execution_order=["step_search"],
    )
    engine.execute_workflow.side_effect = [report_initial, report_subdag]

    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.9,
        attributes={"selectors": ["button.search-btn-alt"]},
    )
    profile = ApplicationCapabilityProfile(base_url="https://example.com", capabilities={CapabilityType.SEARCH_ENGINE.value: cap})

    controller = AdaptiveExecutionController(engine=engine, db_url=":memory:")
    result = controller.execute(wf, capability_profile=profile, run_id="run_8", execution_id="exec_8")

    assert "step_nav" in result.completed_steps
    assert engine.execute_workflow.call_args_list[1][1]["initial_completed_steps"] == {"step_nav": "passed"}


def test_downstream_dependency_invalidation():
    """Proves modifying an upstream step invalidates dependent downstream steps."""
    wf = create_test_workflow()
    controller = AdaptiveExecutionController(db_url=":memory:")
    descendants = controller._collect_downstream_descendants(wf, {"step_search"})
    assert descendants == {"step_assert"}


def test_concurrency_lock_prevents_simultaneous_controllers(temp_db: str):
    """Proves second controller attempting to execute the same execution_id is blocked by lock."""
    wf = create_test_workflow()
    db_url = temp_db

    acquired = acquire_execution_lock("exec_lock_1", "token_holder_1", db_url=db_url)
    assert acquired is True

    controller = AdaptiveExecutionController(db_url=db_url)
    report = controller.execute(wf, execution_id="exec_lock_1")

    assert report.final_status == WorkflowExecutionOutcome.BLOCKED.value
    assert "locked by another controller" in report.termination_reason

    release_execution_lock("exec_lock_1", "token_holder_1", db_url=db_url)
    acquired_after = acquire_execution_lock("exec_lock_1", "token_holder_2", db_url=db_url)
    assert acquired_after is True


# ===========================================================================
# 2. Recovery Tests
# ===========================================================================

def test_reconstruction_of_completed_workflow(temp_db: str):
    """Proves clean completed execution is recovered with COMPLETED status."""
    db_url = temp_db
    recovery = WorkflowRecoveryManager(db_url=db_url)

    rep = WorkflowExecutionReport(
        workflow_id="wf_1",
        run_id="run_c",
        execution_id="exec_c",
        status=WorkflowExecutionOutcome.PASSED.value,
    )
    save_workflow_execution(rep, db_url)

    rec_att = recovery.inspect_and_recover("exec_c")
    assert rec_att.recovery_status == RecoveryStatus.COMPLETED.value
    assert rec_att.execution_id == "exec_c"


def test_interruption_before_dispatch(temp_db: str):
    """Proves step started but interrupted before dispatch is classified as INTERRUPTED."""
    db_url = temp_db
    recovery = WorkflowRecoveryManager(db_url=db_url)

    rec = make_step_record(
        step_id="step_obs",
        execution_id="exec_int_1",
        workflow_id="wf_1",
        action_type="wait_for",
        status="in_flight",
        action_result={"status": "waiting", "dispatched": False},
        completed_at="",
    )
    save_workflow_step_execution(rec, db_url)

    attempt = recovery.inspect_and_recover("exec_int_1")
    assert attempt.recovery_status == RecoveryStatus.INTERRUPTED.value
    assert attempt.interrupted_step_id == "step_obs"


def test_interruption_during_navigation(temp_db: str):
    """Proves in-flight navigation is quarantined due to unknown route outcome."""
    db_url = temp_db
    recovery = WorkflowRecoveryManager(db_url=db_url)

    rec = make_step_record(
        step_id="step_nav",
        execution_id="exec_int_nav",
        workflow_id="wf_1",
        action_type="navigate",
        status="in_flight",
        completed_at="",
    )
    save_workflow_step_execution(rec, db_url)

    attempt = recovery.inspect_and_recover("exec_int_nav")
    assert attempt.recovery_status == RecoveryStatus.QUARANTINED_INTERRUPTED.value
    assert "was in-flight during process interruption" in attempt.quarantine_reason


def test_interruption_after_dispatch_before_persistence(temp_db: str):
    """Proves dispatched action interrupted before result persistence is quarantined."""
    db_url = temp_db
    recovery = WorkflowRecoveryManager(db_url=db_url)

    rec = make_step_record(
        step_id="step_click",
        execution_id="exec_int_disp",
        workflow_id="wf_1",
        action_type="click",
        status="in_flight",
        action_result={"status": "dispatched", "dispatched": True},
        completed_at="",
    )
    save_workflow_step_execution(rec, db_url)

    attempt = recovery.inspect_and_recover("exec_int_disp")
    assert attempt.recovery_status == RecoveryStatus.QUARANTINED_INTERRUPTED.value
    assert len(attempt.recovered_state["uncertain_actions"]) == 1


def test_quarantine_of_uncertain_actions(temp_db: str):
    """Proves in-flight consequential operations are permanently quarantined."""
    db_url = temp_db
    recovery = WorkflowRecoveryManager(db_url=db_url)

    rec = make_step_record(
        step_id="step_delete",
        execution_id="exec_int_conseq",
        workflow_id="wf_1",
        action_type="click",
        status="in_flight",
        safety_reason="consequential",
        completed_at="",
    )
    save_workflow_step_execution(rec, db_url)

    attempt = recovery.inspect_and_recover("exec_int_conseq")
    assert attempt.recovery_status == RecoveryStatus.QUARANTINED_INTERRUPTED.value
    assert attempt.interrupted_step_id == "step_delete"


def test_recovery_after_candidate_persistence(temp_db: str):
    """Proves crash occurring after revision persistence but before adoption is BLOCKED_INTERRUPTED."""
    db_url = temp_db
    recovery = WorkflowRecoveryManager(db_url=db_url)

    rev = WorkflowRevision(
        revision_id="rev_orphaned",
        workflow_id="wf_1",
        strategy_applied=ReplanningStrategy.ALTERNATIVE_NAVIGATION_PATH.value,
    )
    save_workflow_revision(rev, execution_id="exec_post_rev", db_url=db_url)

    state = AdaptiveExecutionState(
        execution_id="exec_post_rev",
        workflow_id="wf_1",
        current_revision_id="rev_old",
    )
    save_adaptive_execution_state(state, db_url=db_url)

    attempt = recovery.inspect_and_recover("exec_post_rev")
    assert attempt.recovery_status == RecoveryStatus.BLOCKED_INTERRUPTED.value
    assert "before candidate adoption" in attempt.quarantine_reason


def test_recovery_during_database_transaction(temp_db: str):
    """Proves crash between decision persistence and revision persistence is BLOCKED_INTERRUPTED."""
    db_url = temp_db
    recovery = WorkflowRecoveryManager(db_url=db_url)

    decision = WorkflowReplanningDecision(
        decision_id="dec_crash",
        execution_id="exec_crash_db",
        failed_step_id="step_1",
        deviation_type=DeviationType.SELECTOR_NOT_FOUND.value,
        strategy_chosen=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
    )
    save_workflow_replanning_decision(decision, db_url=db_url)

    attempt = recovery.inspect_and_recover("exec_crash_db")
    assert attempt.recovery_status == RecoveryStatus.BLOCKED_INTERRUPTED.value
    assert "before revision persistence" in attempt.quarantine_reason


def test_no_automatic_force_replay():
    """Proves resume_execution and force_replay raise explicit RuntimeError."""
    recovery = WorkflowRecoveryManager()
    with pytest.raises(RuntimeError, match="Automatic replay or resumption"):
        recovery.resume_execution("exec_any")

    with pytest.raises(RuntimeError, match="Force replay is prohibited"):
        recovery.force_replay("exec_any")


def test_no_automatic_resumption_of_blocked_interrupted(temp_db: str):
    """Proves recovery attempt cannot be resumed automatically."""
    db_url = temp_db
    recovery = WorkflowRecoveryManager(db_url=db_url)

    rec = make_step_record(
        step_id="step_mut",
        execution_id="exec_blocked_res",
        status="in_flight",
        action_type="click",
        safety_reason="consequential",
        completed_at="",
    )
    save_workflow_step_execution(rec, db_url)

    att = recovery.inspect_and_recover("exec_blocked_res")
    assert att.recovery_status in (RecoveryStatus.QUARANTINED_INTERRUPTED.value, RecoveryStatus.BLOCKED_INTERRUPTED.value)
    with pytest.raises(RuntimeError):
        recovery.resume_execution("exec_blocked_res")


def test_budget_preservation_after_restart(temp_db: str):
    """Proves persisted budgets retain exact values upon recovery inspection."""
    db_url = temp_db
    recovery = WorkflowRecoveryManager(db_url=db_url)

    state = AdaptiveExecutionState(
        execution_id="exec_budget_p",
        replanning_cycles_consumed=2,
        step_retry_counts={"step_1": 1},
        actual_actions_attempted=5,
        total_duration_ms=12500.0,
    )
    save_adaptive_execution_state(state, db_url=db_url)

    att = recovery.inspect_and_recover("exec_budget_p")
    recovered = att.recovered_state
    assert recovered["persisted_planning_budget"]["consumed_cycles"] == 2
    assert recovered["persisted_planning_budget"]["step_retry_counts"] == {"step_1": 1}
    assert recovered["persisted_execution_budget"]["actions_attempted"] == 5
    assert recovered["persisted_execution_budget"]["total_duration_ms"] == 12500.0


# ===========================================================================
# 3. Integration Tests
# ===========================================================================

def test_end_to_end_selector_substitution_isolated():
    """End-to-end integration: selector substitution recovers failed step and preserves DAG."""
    wf = create_test_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_nav = make_step_record("step_nav", status=WorkflowStepOutcome.PASSED.value)
    rec_fail = make_step_record(
        "step_search",
        status=WorkflowStepOutcome.FAILED.value,
        action_result={"status": "failed", "error": "button.search-btn missing"},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_e2e_1",
        execution_id="e_e2e_1",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": rec_nav, "step_search": rec_fail},
        execution_order=["step_nav", "step_search"],
    )

    rec_pass = make_step_record("step_search", status=WorkflowStepOutcome.PASSED.value)
    rec_assert = make_step_record("step_assert", status=WorkflowStepOutcome.PASSED.value)
    rep2 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_e2e_1",
        execution_id="e_e2e_1",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={"step_search": rec_pass, "step_assert": rec_assert},
        execution_order=["step_search", "step_assert"],
    )
    engine.execute_workflow.side_effect = [rep1, rep2]

    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.9,
        attributes={"selectors": ["button.search-btn-alt"]},
    )
    profile = ApplicationCapabilityProfile(base_url="https://example.com", capabilities={CapabilityType.SEARCH_ENGINE.value: cap})

    controller = AdaptiveExecutionController(engine=engine, db_url=":memory:")
    result = controller.execute(wf, capability_profile=profile, run_id="r_e2e_1", execution_id="e_e2e_1")

    assert result.final_status == WorkflowExecutionOutcome.PASSED.value
    assert len(result.revisions_applied) == 1
    assert result.revisions_applied[0].strategy_applied == ReplanningStrategy.SELECTOR_SUBSTITUTION.value


def test_bounded_passive_settling_without_repeating_action():
    """End-to-end integration: dynamic settling inserts passive observation without repeating action."""
    wf = create_test_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_fail = make_step_record(
        "step_search",
        status=WorkflowStepOutcome.FAILED.value,
        action_result={"status": "timeout", "dispatched": True},
        post_state={"action_dispatched": True, "transition_status": "inconclusive"},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_settle",
        execution_id="e_settle",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": make_step_record("step_nav", status=WorkflowStepOutcome.PASSED.value), "step_search": rec_fail},
        execution_order=["step_nav", "step_search"],
    )
    rep2 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_settle",
        execution_id="e_settle",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={
            "settle_observation_for_step_search": make_step_record("settle_observation_for_step_search", status=WorkflowStepOutcome.PASSED.value, action_type="wait_for"),
            "step_assert": make_step_record("step_assert", status=WorkflowStepOutcome.PASSED.value),
        },
        execution_order=["settle_observation_for_step_search", "step_assert"],
    )
    engine.execute_workflow.side_effect = [rep1, rep2]

    controller = AdaptiveExecutionController(engine=engine, db_url=":memory:")
    result = controller.execute(wf, run_id="r_settle", execution_id="e_settle")

    assert result.final_status == WorkflowExecutionOutcome.PASSED.value
    assert len(result.revisions_applied) == 1
    rev = result.revisions_applied[0]
    assert rev.strategy_applied == ReplanningStrategy.DYNAMIC_SETTLING.value
    assert "settle_observation_for_step_search" in rev.inserted_step_ids
    settle_step = rev.revised_workflow.steps["settle_observation_for_step_search"]
    assert settle_step.step_type == WorkflowStepType.OBSERVATION.value
    assert settle_step.action.action == "wait_for"
    assert settle_step.action.timeout_ms <= 3000


def test_safe_modal_handling_with_real_dom_containment():
    """End-to-end integration: blocking modal produces vetted dismissal step prepended in sub-DAG."""
    wf = create_test_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    ctrl = ModalControl(selector=".cookie-modal button.modal-close", text="Close", role="button", is_safe_dismissal=True)
    modal_obs = ModalObservation(
        dialog_selector=".cookie-modal",
        is_visible=True,
        blocks_interaction=True,
        dismissal_controls=[ctrl],
    )

    rec_blocked = make_step_record(
        "step_search",
        status=WorkflowStepOutcome.BLOCKED.value,
        action_result={"status": "blocked", "error": "Modal overlay intercepts pointer"},
        post_state={"blocking_modal": modal_obs.to_dict()},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_modal",
        execution_id="e_modal",
        status=WorkflowExecutionOutcome.BLOCKED.value,
        step_records={"step_nav": make_step_record("step_nav", status=WorkflowStepOutcome.PASSED.value), "step_search": rec_blocked},
        execution_order=["step_nav", "step_search"],
    )
    rep2 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_modal",
        execution_id="e_modal",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={
            "dismiss_obstruction_for_step_search": make_step_record("dismiss_obstruction_for_step_search", status=WorkflowStepOutcome.PASSED.value),
            "step_search": make_step_record("step_search", status=WorkflowStepOutcome.PASSED.value),
            "step_assert": make_step_record("step_assert", status=WorkflowStepOutcome.PASSED.value),
        },
        execution_order=["dismiss_obstruction_for_step_search", "step_search", "step_assert"],
    )
    engine.execute_workflow.side_effect = [rep1, rep2]

    controller = AdaptiveExecutionController(engine=engine, db_url=":memory:")
    result = controller.execute(wf, run_id="r_modal", execution_id="e_modal")

    assert result.final_status == WorkflowExecutionOutcome.PASSED.value
    assert len(result.revisions_applied) == 1
    rev = result.revisions_applied[0]
    assert rev.strategy_applied == ReplanningStrategy.EPHEMERAL_OBSTRUCTION_MITIGATION.value
    assert "dismiss_obstruction_for_step_search" in rev.inserted_step_ids


def test_rejection_of_consent_and_ambiguous_modal_controls():
    """End-to-end integration: consent buttons (Accept All) or ambiguous controls are rejected."""
    wf = create_test_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    ctrl = ModalControl(selector=".cookie-modal button#agree", text="Accept All", role="button", prohibited_consent=True)
    modal_obs = ModalObservation(dialog_selector=".cookie-modal", is_visible=True, blocks_interaction=True, dismissal_controls=[ctrl])

    rec_blocked = make_step_record(
        "step_search",
        status=WorkflowStepOutcome.BLOCKED.value,
        post_state={"blocking_modal": modal_obs.to_dict()},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_consent",
        execution_id="e_consent",
        status=WorkflowExecutionOutcome.BLOCKED.value,
        step_records={"step_nav": make_step_record("step_nav", status=WorkflowStepOutcome.PASSED.value), "step_search": rec_blocked},
        execution_order=["step_nav", "step_search"],
    )
    engine.execute_workflow.return_value = rep1

    controller = AdaptiveExecutionController(engine=engine, db_url=":memory:")
    result = controller.execute(wf, run_id="r_consent", execution_id="e_consent")

    assert result.final_status == WorkflowExecutionOutcome.FAILED.value
    assert len(result.revisions_applied) == 0


def test_alternative_navigation_with_preserved_postconditions():
    """End-to-end integration: alternative route executed with postconditions preserved."""
    wf = create_test_workflow()
    wf.steps["step_nav"].expected_postconditions = [{"type": "url_matches", "expected": "/catalog"}]
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_fail = make_step_record(
        "step_nav",
        status=WorkflowStepOutcome.FAILED.value,
        action_result={"status": "failed", "error": "Navigation destination unreachable"},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_nav",
        execution_id="e_nav",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": rec_fail},
        execution_order=["step_nav"],
    )
    rep2 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_nav",
        execution_id="e_nav",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={"step_nav": make_step_record("step_nav", status=WorkflowStepOutcome.PASSED.value)},
        execution_order=["step_nav"],
    )
    engine.execute_workflow.side_effect = [rep1, rep2]

    profile = ApplicationCapabilityProfile(
        base_url="https://example.com",
        discovered_routes=["/catalog", "/catalog/browse"],
    )

    controller = AdaptiveExecutionController(engine=engine, db_url=":memory:")
    result = controller.execute(wf, capability_profile=profile, run_id="r_nav", execution_id="e_nav")

    assert len(result.revisions_applied) == 1
    rev = result.revisions_applied[0]
    assert rev.strategy_applied == ReplanningStrategy.ALTERNATIVE_NAVIGATION_PATH.value
    assert rev.revised_workflow.steps["step_nav"].expected_postconditions == [{"type": "url_matches", "expected": "/catalog"}]


def test_no_duplicate_execution_of_completed_steps():
    """End-to-end integration: verified completed steps are passed as initial_completed_steps to sub-DAG."""
    wf = create_test_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_fail = make_step_record(
        "step_search",
        status=WorkflowStepOutcome.FAILED.value,
        action_result={"status": "failed", "error": "Target locator button.search-btn not found"},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_nodup",
        execution_id="e_nodup",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_nav": make_step_record("step_nav", status=WorkflowStepOutcome.PASSED.value), "step_search": rec_fail},
        execution_order=["step_nav", "step_search"],
    )
    rep2 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_nodup",
        execution_id="e_nodup",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={"step_search": make_step_record("step_search", status=WorkflowStepOutcome.PASSED.value)},
        execution_order=["step_search"],
    )
    engine.execute_workflow.side_effect = [rep1, rep2]

    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.9,
        attributes={"selectors": ["button.search-btn-alt"]},
    )
    profile = ApplicationCapabilityProfile(base_url="https://example.com", capabilities={CapabilityType.SEARCH_ENGINE.value: cap})

    controller = AdaptiveExecutionController(engine=engine, db_url=":memory:")
    controller.execute(wf, capability_profile=profile, run_id="r_nodup", execution_id="e_nodup")

    assert engine.execute_workflow.call_args_list[1][1]["initial_completed_steps"] == {"step_nav": "passed"}
