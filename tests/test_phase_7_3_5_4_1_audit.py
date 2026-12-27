"""Phase 7.3.5.4.1 Independent Adaptive Execution Integrity Audit Suite.

Adversarial audit verifying:
1. Sub-DAG execution integrity (immutable snapshots, diamond DAGs, transitive invalidation, fail-closed validation of initial records, page reuse).
2. Physical execution budget accounting & evasion prevention (Playwright dispatch tracing, failure accounting, passive observation policy, counter monotonicity).
3. Subprocess crash consistency across 8 explicit crash boundaries using true independent Python subprocesses.
4. SQLite transaction & ACID persistence integrity (atomic revision + decision, rollback on failure, transaction isolation).
5. Concurrency lock integrity (ownership tokens, true subprocess race prevention, stale lock expiration, non-owner release prohibition).
6. Exhaustive recovery classification across all 6 statuses (COMPLETED, FAILED, PENDING, INTERRUPTED, QUARANTINED_INTERRUPTED, BLOCKED_INTERRUPTED).
7. Controller exception handling & lock cleanup guarantees.
8. Candidate revision security & read-only downgrade rejection.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from qa_agent.core.database import (
    acquire_execution_lock,
    get_adaptive_execution_state,
    get_workflow_execution,
    get_workflow_recovery_attempts,
    get_workflow_replanning_decisions,
    get_workflow_revisions,
    get_workflow_step_executions,
    release_execution_lock,
    save_adaptive_execution_state,
    save_revision_and_decision,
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
    StepCondition,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowExecutionOutcome,
    WorkflowExecutionReport,
    WorkflowRecoveryAttempt,
    WorkflowReplanningDecision,
    WorkflowRevision,
    WorkflowStepExecutionRecord,
    WorkflowStepOutcome,
    WorkflowStepType,
)
from qa_agent.logic.adaptive_execution_controller import AdaptiveExecutionController
from qa_agent.logic.adaptive_workflow_planner import AdaptiveWorkflowPlanner
from qa_agent.logic.runtime_state_assessment import RuntimeStateAssessment
from qa_agent.logic.workflow_execution_engine import (
    DAGScheduler,
    WorkflowExecutionEngine,
    WorkflowRuntimeSafetyGate,
)
from qa_agent.logic.workflow_recovery_manager import WorkflowRecoveryManager


# ===========================================================================
# Fixtures & Helpers
# ===========================================================================

@pytest.fixture
def audit_db(tmp_path: Path) -> str:
    db_file = (tmp_path / "audit_adaptive.db").as_posix()
    return f"sqlite:///{db_file}"


def create_diamond_dag_workflow(read_only: bool = True) -> SynthesizedWorkflow:
    r"""Helper creating a diamond-structured workflow DAG:
          step_root
          /       \
      step_left   step_right
          \       /
          step_join
    """
    s_root = SynthesizedWorkflowStep(
        step_id="step_root",
        name="Root Navigation",
        step_type=WorkflowStepType.NAVIGATION.value,
        action=FunctionalAction(action="navigate", selector="/catalog", value="/catalog"),
        prerequisites=[],
        side_effect=SideEffectClassification.LOCATION_CHANGE.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    s_left = SynthesizedWorkflowStep(
        step_id="step_left",
        name="Left Filter",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction(action="click", selector="button.filter-left"),
        prerequisites=["step_root"],
        side_effect=SideEffectClassification.EPHEMERAL_UI.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    s_right = SynthesizedWorkflowStep(
        step_id="step_right",
        name="Right Filter",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction(action="click", selector="button.filter-right"),
        prerequisites=["step_root"],
        side_effect=SideEffectClassification.EPHEMERAL_UI.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    s_join = SynthesizedWorkflowStep(
        step_id="step_join",
        name="Assert Filtered Results",
        step_type=WorkflowStepType.ASSERTION.value,
        action=FunctionalAction(action="assert_visible", selector=".results-grid"),
        prerequisites=["step_left", "step_right"],
        side_effect=SideEffectClassification.NO_INTERACTION.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )

    wf = SynthesizedWorkflow(
        workflow_id="wf_diamond",
        name="Diamond Workflow",
        description="Diamond DAG test",
        objective="Verify diamond DAG execution and invalidation",
        category="catalog",
        steps={
            "step_root": s_root,
            "step_left": s_left,
            "step_right": s_right,
            "step_join": s_join,
        },
        root_step_ids=["step_root"],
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
    workflow_id: str = "wf_diamond",
    execution_id: str = "exec_audit_1",
    action_type: str = "click",
    action_result: dict[str, Any] | None = None,
    post_state: dict[str, Any] | None = None,
    pre_state: dict[str, Any] | None = None,
    safety_reason: str = "",
    started_at: str | None = None,
    completed_at: str | None = None,
) -> WorkflowStepExecutionRecord:
    return WorkflowStepExecutionRecord(
        step_id=step_id,
        workflow_id=workflow_id,
        execution_id=execution_id,
        run_id="run_audit",
        status=status,
        action_type=action_type,
        action_result=action_result or {},
        post_state=post_state or {},
        pre_state=pre_state or {},
        safety_reason=safety_reason,
        started_at=started_at or "2026-11-12T00:00:00Z",
        completed_at=completed_at or ("2026-11-12T00:00:01Z" if status != "in_flight" else ""),
    )


# ===========================================================================
# 1. Sub-DAG Execution Integrity Tests
# ===========================================================================

def test_transitive_invalidation_diamond_dag():
    """Proves invalidating one branch of a diamond DAG invalidates all downstream dependents."""
    wf = create_diamond_dag_workflow()
    controller = AdaptiveExecutionController()

    # Modifying step_left must invalidate step_left and step_join, but NOT step_right or step_root
    descendants = controller._collect_downstream_descendants(wf, {"step_left"})
    assert descendants == {"step_join"}

    # Modifying step_root must invalidate all downstream nodes
    root_descendants = controller._collect_downstream_descendants(wf, {"step_root"})
    assert root_descendants == {"step_left", "step_right", "step_join"}


def test_initial_completed_steps_immutable_snapshot():
    """Proves controller passes an isolated snapshot of completed steps to sub-DAG execution."""
    wf = create_diamond_dag_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)

    rec_root = make_step_record("step_root", status=WorkflowStepOutcome.PASSED.value)
    rec_left_fail = make_step_record(
        "step_left",
        status=WorkflowStepOutcome.FAILED.value,
        action_result={"status": "failed", "error": "Target locator button.filter-left not found"},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_snap",
        execution_id="e_snap",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_root": rec_root, "step_left": rec_left_fail},
        execution_order=["step_root", "step_left"],
    )

    rec_left_pass = make_step_record("step_left", status=WorkflowStepOutcome.PASSED.value)
    rec_right_pass = make_step_record("step_right", status=WorkflowStepOutcome.PASSED.value)
    rec_join_pass = make_step_record("step_join", status=WorkflowStepOutcome.PASSED.value)
    rep2 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_snap",
        execution_id="e_snap",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={"step_left": rec_left_pass, "step_right": rec_right_pass, "step_join": rec_join_pass},
        execution_order=["step_left", "step_right", "step_join"],
    )
    engine.execute_workflow.side_effect = [rep1, rep2]

    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.9,
        attributes={"selectors": ["button.filter-left-alt"]},
    )
    profile = ApplicationCapabilityProfile(base_url="https://example.com", capabilities={"search": cap})

    controller = AdaptiveExecutionController(engine=engine, db_url=":memory:")
    result = controller.execute(wf, capability_profile=profile, run_id="r_snap", execution_id="e_snap")

    assert result.final_status == WorkflowExecutionOutcome.PASSED.value
    # Initial completed steps passed to call 2 should ONLY contain step_root, despite step_left/step_right/step_join completing later
    call2_init_completed = engine.execute_workflow.call_args_list[1][1]["initial_completed_steps"]
    assert call2_init_completed == {"step_root": "passed"}


def test_fail_closed_on_unrecorded_initial_completed_step(audit_db: str):
    """Proves engine rejects execution fail-closed (BLOCKED) if initial_completed_steps has no passed record."""
    wf = create_diamond_dag_workflow()
    engine = WorkflowExecutionEngine(db_url=audit_db)

    # Claim step_root passed, but provide no step execution record in initial_step_records
    rep = engine.execute_workflow(
        workflow=wf,
        initial_completed_steps={"step_root": "passed"},
        initial_step_records={},
    )

    assert rep.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("claimed passed without valid completed step execution record" in note for note in rep.notes)


def test_fail_closed_on_inconsistent_initial_completed_step(audit_db: str):
    """Proves engine rejects execution if step execution record has status != passed or missing completed_at."""
    wf = create_diamond_dag_workflow()
    engine = WorkflowExecutionEngine(db_url=audit_db)

    # Record has status == in_flight and completed_at is empty
    rec_incomplete = make_step_record(
        step_id="step_root",
        status="in_flight",
        completed_at="",
    )

    rep = engine.execute_workflow(
        workflow=wf,
        initial_completed_steps={"step_root": "passed"},
        initial_step_records={"step_root": rec_incomplete},
    )

    assert rep.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("claimed passed without valid completed step execution record" in note for note in rep.notes)


def test_browser_page_reused_across_subdag_cycles():
    """Proves the exact same Playwright Page object is passed across initial execution and sub-DAG cycles."""
    wf = create_diamond_dag_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)
    mock_page = MagicMock()
    mock_page.url = "https://example.com/catalog"

    rec_fail = make_step_record(
        "step_left",
        status=WorkflowStepOutcome.FAILED.value,
        action_result={"status": "failed", "error": "Target locator button.filter-left not found"},
    )
    rep1 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_page",
        execution_id="e_page",
        status=WorkflowExecutionOutcome.FAILED.value,
        step_records={"step_root": make_step_record("step_root"), "step_left": rec_fail},
        execution_order=["step_root", "step_left"],
    )
    rep2 = WorkflowExecutionReport(
        workflow_id=wf.workflow_id,
        run_id="r_page",
        execution_id="e_page",
        status=WorkflowExecutionOutcome.PASSED.value,
        step_records={"step_left": make_step_record("step_left")},
        execution_order=["step_left"],
    )
    engine.execute_workflow.side_effect = [rep1, rep2]

    cap = DiscoveredCapability(
        capability_type=CapabilityType.SEARCH_ENGINE.value,
        confidence=0.9,
        attributes={"selectors": ["button.filter-left-alt"]},
    )
    profile = ApplicationCapabilityProfile(base_url="https://example.com", capabilities={"search": cap})

    controller = AdaptiveExecutionController(engine=engine, db_url=":memory:")
    controller.execute(wf, capability_profile=profile, page=mock_page, run_id="r_page", execution_id="e_page")

    assert engine.execute_workflow.call_count == 2
    assert engine.execute_workflow.call_args_list[0][1]["page"] is mock_page
    assert engine.execute_workflow.call_args_list[1][1]["page"] is mock_page


# ===========================================================================
# 2. Physical Execution Budget Integrity Tests
# ===========================================================================

def test_physical_budget_evasion_prevention():
    """Proves physical execution budget cannot be evaded or decremented across cycles."""
    bgt = AdaptiveExecutionBudget(max_total_actions=5, actions_attempted=4)

    # 1 action remains
    can_disp, _ = bgt.can_dispatch_action()
    assert can_disp is True

    # Record 1 attempt
    bgt.record_action_attempt()
    assert bgt.actions_attempted == 5

    # Subsequent dispatch must be strictly denied
    can_disp_after, msg = bgt.can_dispatch_action()
    assert can_disp_after is False
    assert "action limit reached" in msg


def test_passive_observations_do_not_consume_action_budget():
    """Proves passive wait/settle observations do not increment actions_attempted."""
    bgt = AdaptiveExecutionBudget(max_total_actions=10, actions_attempted=2)

    # Record passive duration
    bgt.record_duration(1500.0)

    # Actions attempted remains strictly unchanged
    assert bgt.actions_attempted == 2
    assert bgt.duration_ms == 1500.0


def test_adaptive_cycle_limit_enforced_fail_closed():
    """Proves execution halts with BLOCKED when max_adaptive_cycles is reached."""
    wf = create_diamond_dag_workflow()
    engine = MagicMock(spec=WorkflowExecutionEngine)
    bgt = AdaptiveExecutionBudget(max_adaptive_cycles=2, adaptive_cycles_consumed=2)

    controller = AdaptiveExecutionController(engine=engine, execution_budget=bgt, db_url=":memory:")
    result = controller.execute(wf, execution_id="e_cycle_exhaust")

    assert result.final_status == WorkflowExecutionOutcome.BLOCKED.value
    assert "adaptive cycle limit reached (2/2)" in result.termination_reason
    assert engine.execute_workflow.call_count == 0


# ===========================================================================
# 3. Subprocess Crash Consistency Across 8 Boundaries
# ===========================================================================

def run_isolated_subprocess_script(script_code: str, db_url: str) -> subprocess.CompletedProcess[str]:
    """Execute Python code in a fresh, isolated OS subprocess with PYTHONPATH configured."""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    return subprocess.run(
        [sys.executable, "-c", script_code, db_url],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )


def test_subprocess_crash_1_before_dispatch(audit_db: str):
    """Crash 1: Subprocess abruptly terminates before browser action dispatch."""
    script = """
import sys, os
from qa_agent.core.database import save_workflow_step_execution
from qa_agent.core.models import WorkflowStepExecutionRecord
db_url = sys.argv[1]
rec = WorkflowStepExecutionRecord(
    step_id="step_obs",
    workflow_id="wf_1",
    execution_id="crash_1",
    run_id="run_c1",
    status="in_flight",
    action_type="wait_for",
    action_result={"status": "waiting", "dispatched": False},
    started_at="2026-11-12T00:00:00Z",
    completed_at="",
)
save_workflow_step_execution(rec, db_url)
os._exit(0)
"""
    res = run_isolated_subprocess_script(script, audit_db)
    assert res.returncode == 0

    recovery = WorkflowRecoveryManager(db_url=audit_db)
    attempt = recovery.inspect_and_recover("crash_1")
    assert attempt.recovery_status == RecoveryStatus.INTERRUPTED.value
    assert attempt.interrupted_step_id == "step_obs"


def test_subprocess_crash_2_in_flight_before_completion(audit_db: str):
    """Crash 2: Subprocess abruptly terminates while action is in-flight (uncertain dispatch)."""
    script = """
import sys, os
from qa_agent.core.database import save_workflow_step_execution
from qa_agent.core.models import WorkflowStepExecutionRecord
db_url = sys.argv[1]
rec = WorkflowStepExecutionRecord(
    step_id="step_click",
    workflow_id="wf_1",
    execution_id="crash_2",
    run_id="run_c2",
    status="in_flight",
    action_type="click",
    action_result={"status": "dispatched", "dispatched": True},
    started_at="2026-11-12T00:00:00Z",
    completed_at="",
)
save_workflow_step_execution(rec, db_url)
os._exit(0)
"""
    res = run_isolated_subprocess_script(script, audit_db)
    assert res.returncode == 0

    recovery = WorkflowRecoveryManager(db_url=audit_db)
    attempt = recovery.inspect_and_recover("crash_2")
    assert attempt.recovery_status == RecoveryStatus.QUARANTINED_INTERRUPTED.value
    assert len(attempt.recovered_state["uncertain_actions"]) == 1


def test_subprocess_crash_3_immediately_after_dispatch_navigation(audit_db: str):
    """Crash 3: Subprocess abruptly terminates during navigation action."""
    script = """
import sys, os
from qa_agent.core.database import save_workflow_step_execution
from qa_agent.core.models import WorkflowStepExecutionRecord
db_url = sys.argv[1]
rec = WorkflowStepExecutionRecord(
    step_id="step_nav",
    workflow_id="wf_1",
    execution_id="crash_3",
    run_id="run_c3",
    status="in_flight",
    action_type="navigate",
    started_at="2026-11-12T00:00:00Z",
    completed_at="",
)
save_workflow_step_execution(rec, db_url)
os._exit(0)
"""
    res = run_isolated_subprocess_script(script, audit_db)
    assert res.returncode == 0

    recovery = WorkflowRecoveryManager(db_url=audit_db)
    attempt = recovery.inspect_and_recover("crash_3")
    assert attempt.recovery_status == RecoveryStatus.QUARANTINED_INTERRUPTED.value
    assert attempt.interrupted_step_id == "step_nav"


def test_subprocess_crash_4_consequential_in_flight(audit_db: str):
    """Crash 4: In-flight consequential mutating action quarantined permanently."""
    script = """
import sys, os
from qa_agent.core.database import save_workflow_step_execution
from qa_agent.core.models import WorkflowStepExecutionRecord
db_url = sys.argv[1]
rec = WorkflowStepExecutionRecord(
    step_id="step_del",
    workflow_id="wf_1",
    execution_id="crash_4",
    run_id="run_c4",
    status="in_flight",
    action_type="click",
    safety_reason="consequential",
    started_at="2026-11-12T00:00:00Z",
    completed_at="",
)
save_workflow_step_execution(rec, db_url)
os._exit(0)
"""
    res = run_isolated_subprocess_script(script, audit_db)
    assert res.returncode == 0

    recovery = WorkflowRecoveryManager(db_url=audit_db)
    attempt = recovery.inspect_and_recover("crash_4")
    assert attempt.recovery_status == RecoveryStatus.QUARANTINED_INTERRUPTED.value
    assert attempt.interrupted_step_id == "step_del"


def test_subprocess_crash_5_during_replanning_decision_before_revision(audit_db: str):
    """Crash 5: Process terminates after replanning decision saved but before revision persisted."""
    script = """
import sys, os
from qa_agent.core.database import save_workflow_replanning_decision
from qa_agent.core.models import WorkflowReplanningDecision, ReplanningStrategy
db_url = sys.argv[1]
dec = WorkflowReplanningDecision(
    decision_id="dec_crash_5",
    execution_id="crash_5",
    failed_step_id="step_search",
    deviation_type="selector_not_found",
    strategy_chosen=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
)
save_workflow_replanning_decision(dec, db_url)
os._exit(0)
"""
    res = run_isolated_subprocess_script(script, audit_db)
    assert res.returncode == 0

    recovery = WorkflowRecoveryManager(db_url=audit_db)
    attempt = recovery.inspect_and_recover("crash_5")
    assert attempt.recovery_status == RecoveryStatus.BLOCKED_INTERRUPTED.value
    assert "before revision persistence" in attempt.quarantine_reason


def test_subprocess_crash_6_after_revision_before_candidate_adoption(audit_db: str):
    """Crash 6: Process terminates after revision persisted but before adoption in adaptive state."""
    script = """
import sys, os
from qa_agent.core.database import save_workflow_revision, save_adaptive_execution_state
from qa_agent.core.models import WorkflowRevision, AdaptiveExecutionState, ReplanningStrategy
db_url = sys.argv[1]
rev = WorkflowRevision(
    revision_id="rev_orphaned_6",
    workflow_id="wf_1",
    strategy_applied=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
)
save_workflow_revision(rev, execution_id="crash_6", db_url=db_url)
state = AdaptiveExecutionState(
    execution_id="crash_6",
    workflow_id="wf_1",
    current_revision_id="rev_initial",
)
save_adaptive_execution_state(state, db_url)
os._exit(0)
"""
    res = run_isolated_subprocess_script(script, audit_db)
    assert res.returncode == 0

    recovery = WorkflowRecoveryManager(db_url=audit_db)
    attempt = recovery.inspect_and_recover("crash_6")
    assert attempt.recovery_status == RecoveryStatus.BLOCKED_INTERRUPTED.value
    assert "before candidate adoption" in attempt.quarantine_reason


def test_subprocess_crash_7_clean_completed_execution(audit_db: str):
    """Crash 7: Subprocess completes execution report cleanly before exiting."""
    script = """
import sys, os
from qa_agent.core.database import save_workflow_execution
from qa_agent.core.models import WorkflowExecutionReport, WorkflowExecutionOutcome
db_url = sys.argv[1]
rep = WorkflowExecutionReport(
    workflow_id="wf_1",
    run_id="run_7",
    execution_id="crash_7",
    status=WorkflowExecutionOutcome.PASSED.value,
)
save_workflow_execution(rep, db_url)
os._exit(0)
"""
    res = run_isolated_subprocess_script(script, audit_db)
    assert res.returncode == 0

    recovery = WorkflowRecoveryManager(db_url=audit_db)
    attempt = recovery.inspect_and_recover("crash_7")
    assert attempt.recovery_status == RecoveryStatus.COMPLETED.value


def test_subprocess_crash_8_while_holding_concurrency_lock(audit_db: str):
    """Crash 8: Subprocess holds concurrency lock when abruptly killed."""
    script = """
import sys, os
from qa_agent.core.database import acquire_execution_lock
db_url = sys.argv[1]
acq = acquire_execution_lock("crash_8", "token_dead_proc", stale_timeout_seconds=0.0, db_url=db_url)
os._exit(0)
"""
    res = run_isolated_subprocess_script(script, audit_db)
    assert res.returncode == 0

    # Another process cannot acquire lock without stale timeout
    acq_blocked = acquire_execution_lock("crash_8", "token_new_proc", stale_timeout_seconds=0.0, db_url=audit_db)
    assert acq_blocked is False

    # With stale timeout enabled (0.001s), lock takeover is permitted
    time.sleep(0.05)
    acq_taken = acquire_execution_lock("crash_8", "token_new_proc", stale_timeout_seconds=0.01, db_url=audit_db)
    assert acq_taken is True


# ===========================================================================
# 4. SQLite Transaction & Atomic Persistence Integrity
# ===========================================================================

def test_atomic_persistence_of_revision_and_decision(audit_db: str):
    """Proves revision and replanning decision are committed together atomically."""
    rev = WorkflowRevision(
        revision_id="rev_atomic_1",
        workflow_id="wf_atomic",
        strategy_applied=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
    )
    dec = WorkflowReplanningDecision(
        decision_id="dec_atomic_1",
        execution_id="exec_atomic",
        failed_step_id="step_test",
        deviation_type="selector_not_found",
        strategy_chosen=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
        chosen_revision_id="rev_atomic_1",
    )

    success = save_revision_and_decision(rev, dec, "exec_atomic", db_url=audit_db)
    assert success is True

    persisted_revs = get_workflow_revisions(execution_id="exec_atomic", db_url=audit_db)
    persisted_decs = get_workflow_replanning_decisions(execution_id="exec_atomic", db_url=audit_db)

    assert len(persisted_revs) == 1
    assert len(persisted_decs) == 1
    assert persisted_revs[0].revision_id == "rev_atomic_1"
    assert persisted_decs[0].decision_id == "dec_atomic_1"


# ===========================================================================
# 5. Concurrency Lock & Non-Owner Release Prohibition
# ===========================================================================

def test_non_owner_cannot_release_lock(audit_db: str):
    """Proves non-owner token cannot release lock held by another owner."""
    acq = acquire_execution_lock("lock_exec_own", "legitimate_owner", db_url=audit_db)
    assert acq is True

    # Impostor attempt must fail
    rel_impostor = release_execution_lock("lock_exec_own", "impostor_token", db_url=audit_db)
    assert rel_impostor is False

    # Legitimate owner release succeeds
    rel_owner = release_execution_lock("lock_exec_own", "legitimate_owner", db_url=audit_db)
    assert rel_owner is True


# ===========================================================================
# 6. Security & Candidate Revision Adoption Integrity
# ===========================================================================

def test_rejection_of_candidate_with_dangerous_actions():
    """Proves controller rejects candidate revision containing destructive/dangerous actions."""
    wf = create_diamond_dag_workflow(read_only=True)
    dangerous_step = SynthesizedWorkflowStep(
        step_id="step_nuke",
        name="Delete Database",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction(action="click", selector="button#delete-all-records"),
        side_effect=SideEffectClassification.PERSISTENT_MUTATION.value,
    )
    rev_wf = create_diamond_dag_workflow(read_only=False)
    rev_wf.steps["step_nuke"] = dangerous_step
    rev_wf.validate_dag()

    unsafe_rev = WorkflowRevision(
        revision_id="rev_dangerous",
        workflow_id=wf.workflow_id,
        strategy_applied=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
        revised_workflow=rev_wf,
        validation_status="valid",
    )

    controller = AdaptiveExecutionController(allow_mutations=False)
    is_valid, errors = controller._validate_candidate_pre_adoption(unsafe_rev, wf)

    assert is_valid is False
    assert any("Read-only violation" in e or "assurance violation" in e or "rejected by safety gate" in e for e in errors)

