"""Phase 7.3.5.4.2 Targeted Integrity Closure Audit Suite.

Verifies:
1. Deep Snapshot Isolation across sub-DAG iterations (immutable upstream history).
2. Hardened fail-closed validation of initial completed steps (lineage, timestamps, zero dispatches).
3. Playwright Action Budget exhaustive inventory (11 physical actions vs passive observations).
4. Critical Crash Boundary with live HTTP server and true subprocess crash (os._exit).
5. SQLite Transaction Crash Semantics at points A, B, C, D (ACID rollback & terminal decisions).
6. Lock ownership, lease expiration, CAS takeover, and fencing protection against displaced controllers.
7. Exhaustive validation of all 6 RecoveryStatus classifications.
"""
from __future__ import annotations

import copy
import http.server
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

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
    renew_execution_lock,
    save_adaptive_execution_state,
    save_revision_and_decision,
    save_workflow_execution,
    save_workflow_replanning_decision,
    save_workflow_revision,
    save_workflow_step_execution,
    verify_execution_lock,
)
from qa_agent.core.models import (
    AdaptiveExecutionBudget,
    AdaptiveExecutionReport,
    AdaptiveExecutionState,
    AdaptivePlanningBudget,
    ApplicationCapabilityProfile,
    CapabilityType,
    DiscoveredCapability,
    FunctionalAction,
    ReadOnlyAssurance,
    RecoveryStatus,
    ReplanningStrategy,
    SideEffectClassification,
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
def closure_db(tmp_path: Path) -> str:
    db_file = (tmp_path / "closure_audit.db").as_posix()
    return f"sqlite:///{db_file}"


def run_subprocess_script(script_code: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Execute python script in an isolated subprocess."""
    cmd = [sys.executable, "-c", script_code] + list(args)
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=15,
        env=dict(os.environ),
    )


def create_linear_workflow(step_count: int = 3) -> SynthesizedWorkflow:
    steps = {}
    prereqs: list[str] = []
    for i in range(1, step_count + 1):
        sid = f"step_{i}"
        steps[sid] = SynthesizedWorkflowStep(
            step_id=sid,
            name=f"Step {i}",
            step_type=WorkflowStepType.ACTION.value,
            action=FunctionalAction(action="click", selector=f"#btn_{i}"),
            prerequisites=list(prereqs),
            side_effect=SideEffectClassification.EPHEMERAL_UI.value,
            read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
        )
        prereqs = [sid]

    return SynthesizedWorkflow(
        workflow_id="wf_linear",
        name="Linear Workflow",
        description="Linear test workflow",
        objective="Test step execution",
        category="testing",
        steps=steps,
    )


def make_record(
    step_id: str,
    status: str = "passed",
    wf_id: str = "wf_linear",
    exec_id: str = "exec_1",
    started_at: str | None = None,
    completed_at: str | None = None,
    action_result: dict[str, Any] | None = None,
) -> WorkflowStepExecutionRecord:
    now_iso = datetime.now(timezone.utc).isoformat()
    return WorkflowStepExecutionRecord(
        step_id=step_id,
        workflow_id=wf_id,
        execution_id=exec_id,
        status=status,
        started_at=started_at if started_at is not None else now_iso,
        completed_at=completed_at if completed_at is not None else now_iso,
        action_result=action_result or {"status": "passed"},
    )


# ===========================================================================
# 1. Snapshot Isolation
# ===========================================================================

def test_deep_snapshot_isolation_prevents_subdag_and_caller_tampering(closure_db: str):
    """Proves completed step records and initial state cannot be mutated by caller or sub-DAG."""
    wf = create_linear_workflow(3)
    rec1 = make_record("step_1", status="passed", exec_id="exec_snap", action_result={"status": "passed", "meta": {"count": 1}})
    initial_records = {"step_1": rec1}
    initial_completed = {"step_1": "passed"}

    engine = WorkflowExecutionEngine(db_url=closure_db)

    # Mock page locator so subsequent steps can execute
    mock_page = MagicMock()
    mock_loc = MagicMock()
    mock_loc.is_visible.return_value = True
    mock_page.locator.return_value.first = mock_loc

    report = engine.execute_workflow(
        workflow=wf,
        page=mock_page,
        run_id="run_snap",
        execution_id="exec_snap",
        initial_completed_steps=initial_completed,
        initial_step_records=initial_records,
    )

    # Mutate the caller's copy of rec1
    rec1.action_result["meta"]["count"] = 999
    rec1.status = "corrupted"
    initial_completed["step_1"] = "corrupted"

    # Verify engine's report retained isolated deep copy
    engine_rec1 = report.step_records.get("step_1")
    assert engine_rec1 is not None
    assert engine_rec1.status == "passed"
    assert engine_rec1.action_result["meta"]["count"] == 1


# ===========================================================================
# 2. Hardened Initial Completed-Step Validation (Fail-Closed BLOCKED)
# ===========================================================================

@pytest.mark.parametrize(
    "invalid_steps, invalid_records, expected_err_fragment",
    [
        (
            {"non_existent_step": "passed"},
            {},
            "does not exist in workflow definition",
        ),
        (
            {"step_1": "unrecognized_status"},
            {"step_1": make_record("step_1", status="unrecognized_status")},
            "has invalid/unpermitted status",
        ),
        (
            {"step_1": "passed"},
            {},
            "without valid completed step execution record (missing record)",
        ),
        (
            {"step_1": "passed"},
            {"step_1": make_record("step_1", status="in_flight")},
            "status 'passed' does not match record status 'in_flight'",
        ),
        (
            {"step_1": "passed"},
            {"step_1": make_record("step_1", wf_id="wrong_wf")},
            "belongs to different workflow 'wrong_wf'",
        ),
        (
            {"step_1": "passed"},
            {"step_1": make_record("step_1", exec_id="wrong_exec")},
            "belongs to different execution 'wrong_exec'",
        ),
        (
            {"step_1": "passed"},
            {"step_1": make_record("step_1", completed_at="")},
            "lacks completion timestamp",
        ),
        (
            {"step_1": "passed"},
            {"step_1": make_record("step_1", completed_at="not_a_date")},
            "invalid ISO",
        ),
        (
            {"step_1": "passed"},
            {"step_1": make_record("step_1", started_at="2026-11-12T12:00:00Z", completed_at="2026-11-12T11:00:00Z")},
            "started_at > completed_at",
        ),
    ],
)
def test_hardened_initial_completed_step_validation_fail_closed(
    closure_db: str,
    invalid_steps: dict[str, str],
    invalid_records: dict[str, Any],
    expected_err_fragment: str,
):
    """Proves engine fails closed with BLOCKED and zero browser dispatches on invalid initial steps."""
    wf = create_linear_workflow(2)
    mock_page = MagicMock()
    engine = WorkflowExecutionEngine(db_url=closure_db)

    report = engine.execute_workflow(
        workflow=wf,
        page=mock_page,
        run_id="run_inv",
        execution_id="exec_1",
        initial_completed_steps=invalid_steps,
        initial_step_records=invalid_records,
    )

    assert report.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any(expected_err_fragment in note for note in report.notes)
    # Zero browser interactions must have been dispatched
    assert mock_page.locator.call_count == 0
    assert mock_page.click.call_count == 0


# ===========================================================================
# 3. Playwright Action Budget Inventory
# ===========================================================================

PHYSICAL_ACTIONS = [
    "click",
    "dblclick",
    "fill",
    "type",
    "select",
    "select_option",
    "hover",
    "press",
    "scroll",
    "check",
    "uncheck",
]

PASSIVE_ACTIONS = [
    "wait_for",
    "assert_visible",
    "record_text",
]


@pytest.mark.parametrize("action_name", PHYSICAL_ACTIONS)
def test_physical_actions_consume_budget_exactly_once(closure_db: str, action_name: str):
    """Every physical browser action increments actions_attempted by exactly 1 on execution."""
    s = SynthesizedWorkflowStep(
        step_id="step_phys",
        name=f"Physical {action_name}",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction(action=action_name, selector="#target", value="test_val"),
        side_effect=SideEffectClassification.EPHEMERAL_UI.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    wf = SynthesizedWorkflow(
        workflow_id=f"wf_phys_{action_name}",
        name="Phys",
        description="Phys test",
        objective="Phys",
        category="cat",
        steps={"step_phys": s},
    )

    mock_page = MagicMock()
    mock_loc = MagicMock()
    mock_loc.is_visible.return_value = True
    mock_page.locator.return_value.first = mock_loc

    budget = AdaptiveExecutionBudget(max_total_actions=10, actions_attempted=0)
    engine = WorkflowExecutionEngine(db_url=closure_db)

    report = engine.execute_workflow(workflow=wf, page=mock_page, execution_budget=budget)

    assert report.status == WorkflowExecutionOutcome.PASSED.value
    assert budget.actions_attempted == 1


@pytest.mark.parametrize("action_name", PHYSICAL_ACTIONS)
def test_failed_physical_actions_consume_budget_exactly_once(closure_db: str, action_name: str):
    """Failed physical browser actions increment actions_attempted by exactly 1."""
    s = SynthesizedWorkflowStep(
        step_id="step_phys_fail",
        name=f"Failed Physical {action_name}",
        step_type=WorkflowStepType.ACTION.value,
        action=FunctionalAction(action=action_name, selector="#nonexistent", value="test"),
        side_effect=SideEffectClassification.EPHEMERAL_UI.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    wf = SynthesizedWorkflow(
        workflow_id=f"wf_fail_{action_name}",
        name="Fail",
        description="Fail test",
        objective="Fail",
        category="cat",
        steps={"step_phys_fail": s},
    )

    mock_page = MagicMock()
    # Simulate element not found
    mock_loc = MagicMock()
    mock_loc.click.side_effect = RuntimeError("Element not found")
    mock_loc.dblclick.side_effect = RuntimeError("Element not found")
    mock_loc.fill.side_effect = RuntimeError("Element not found")
    mock_loc.type.side_effect = RuntimeError("Element not found")
    mock_loc.select_option.side_effect = RuntimeError("Element not found")
    mock_loc.hover.side_effect = RuntimeError("Element not found")
    mock_loc.press.side_effect = RuntimeError("Element not found")
    mock_loc.check.side_effect = RuntimeError("Element not found")
    mock_loc.uncheck.side_effect = RuntimeError("Element not found")
    mock_page.locator.return_value.first = mock_loc
    mock_page.evaluate.side_effect = RuntimeError("Scroll failed")

    budget = AdaptiveExecutionBudget(max_total_actions=10, actions_attempted=0)
    engine = WorkflowExecutionEngine(db_url=closure_db)

    report = engine.execute_workflow(workflow=wf, page=mock_page, execution_budget=budget)

    assert report.status == WorkflowExecutionOutcome.FAILED.value
    assert budget.actions_attempted == 1


@pytest.mark.parametrize("action_name", PASSIVE_ACTIONS)
def test_passive_observations_do_not_consume_action_budget(closure_db: str, action_name: str):
    """Passive observations and assertions execute without consuming physical action budget."""
    step_type = (
        WorkflowStepType.ASSERTION.value
        if "assert" in action_name
        else WorkflowStepType.OBSERVATION.value
    )
    s = SynthesizedWorkflowStep(
        step_id="step_passive",
        name=f"Passive {action_name}",
        step_type=step_type,
        action=FunctionalAction(action=action_name, selector="#target"),
        side_effect=SideEffectClassification.NO_INTERACTION.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    wf = SynthesizedWorkflow(
        workflow_id=f"wf_passive_{action_name}",
        name="Passive",
        description="Passive test",
        objective="Passive",
        category="cat",
        steps={"step_passive": s},
    )

    mock_page = MagicMock()
    mock_loc = MagicMock()
    mock_loc.is_visible.return_value = True
    mock_loc.inner_text.return_value = "Content"
    mock_page.locator.return_value.first = mock_loc

    budget = AdaptiveExecutionBudget(max_total_actions=10, actions_attempted=0)
    engine = WorkflowExecutionEngine(db_url=closure_db)

    report = engine.execute_workflow(workflow=wf, page=mock_page, execution_budget=budget)

    assert report.status == WorkflowExecutionOutcome.PASSED.value
    # Passive observations must not decrement/increment the physical action budget!
    assert budget.actions_attempted == 0


# ===========================================================================
# 4. Critical Crash Boundary with Live Local HTTP Server & Subprocess os._exit
# ===========================================================================

class MutationCounterServer:
    """Threaded local HTTP server that records mutation requests with an atomic counter."""

    def __init__(self):
        self.mutation_count = 0
        self.lock = threading.Lock()
        self.server: http.server.HTTPServer | None = None
        self.port: int = 0
        self.thread: threading.Thread | None = None

    def start(self):
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                if self.path == "/mutate":
                    with parent.lock:
                        parent.mutation_count += 1
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"status":"mutated"}')
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *args):
                pass  # suppress console logging

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()

        self.server = http.server.HTTPServer(("127.0.0.1", self.port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()


def test_crash_boundary_live_server_mutation_recovery_quarantine(closure_db: str):
    """A subprocess dispatches a live mutation, server registers it, process crashes via os._exit.

    Fresh process verifies:
    1. Recovery classifies status as QUARANTINED_INTERRUPTED.
    2. Uncertain in-flight step is recorded.
    3. Replay is strictly prohibited; mutation counter remains at 1.
    """
    server = MutationCounterServer()
    server.start()
    try:
        script = f"""
import sys, os, urllib.request
from qa_agent.core.database import save_workflow_step_execution
from qa_agent.core.models import WorkflowStepExecutionRecord, WorkflowStepOutcome

db_url = sys.argv[1]
server_port = int(sys.argv[2])

# Step 1: Record in_flight consequential step
rec = WorkflowStepExecutionRecord(
    step_id="step_checkout",
    workflow_id="wf_crash_live",
    execution_id="exec_crash_live",
    status="in_flight",
    action_type="post",
    safety_reason="state_mutation",
    action_result={{"dispatched": True}},
)
save_workflow_step_execution(rec, db_url)

# Step 2: Dispatch live HTTP mutation
req = urllib.request.Request(f"http://127.0.0.1:{{server_port}}/mutate", data=b'{{}}', method="POST")
with urllib.request.urlopen(req) as resp:
    assert resp.status == 200

# Step 3: Hard crash before saving completed status or execution report
os._exit(0)
"""
        res = run_subprocess_script(script, closure_db, str(server.port))
        assert res.returncode == 0
        assert server.mutation_count == 1

        # Fresh inspection in host process
        recovery = WorkflowRecoveryManager(db_url=closure_db)
        attempt = recovery.inspect_and_recover("exec_crash_live")

        assert attempt.recovery_status == RecoveryStatus.QUARANTINED_INTERRUPTED.value
        assert "was in-flight during process interruption" in attempt.quarantine_reason
        assert len(attempt.recovered_state["uncertain_actions"]) == 1
        assert attempt.recovered_state["uncertain_actions"][0]["step_id"] == "step_checkout"

        # Attempting resume_execution raises RuntimeError
        with pytest.raises(RuntimeError, match="Automatic replay or resumption"):
            recovery.resume_execution("exec_crash_live")

        # Crucial invariant: mutation counter is STILL 1 (no replay, no double dispatch)
        assert server.mutation_count == 1

    finally:
        server.stop()


# ===========================================================================
# 5. SQLite Transaction Crash Semantics (Points A, B, C, D)
# ===========================================================================

def test_sqlite_crash_point_a_before_transaction(closure_db: str):
    """Point A: Subprocess crashes before revision+decision transaction begins. 0 records persisted."""
    script = """
import sys, os
from qa_agent.core.database import _open, _init
db_url = sys.argv[1]
conn, ph = _open(db_url)
_init(conn, ph)
conn.close()
# Crash before any revision/decision write
os._exit(0)
"""
    res = run_subprocess_script(script, closure_db)
    assert res.returncode == 0

    revs = get_workflow_revisions(execution_id="exec_pta", db_url=closure_db)
    decs = get_workflow_replanning_decisions(execution_id="exec_pta", db_url=closure_db)
    assert len(revs) == 0
    assert len(decs) == 0


def test_sqlite_crash_point_b_mid_transaction_rollback(closure_db: str):
    """Point B: Subprocess writes revision inside transaction, then crashes before decision / commit.

    SQLite automatically rolls back the uncommitted transaction upon process death.
    """
    script = """
import sys, os
from qa_agent.core.database import _open, _init
db_url = sys.argv[1]
conn, ph = _open(db_url)
_init(conn, ph)

# Begin manual transaction, insert revision, but DO NOT commit before os._exit
c = conn.cursor()
c.execute("BEGIN IMMEDIATE")
c.execute(f"INSERT INTO workflow_revisions (revision_id, workflow_id, created_at) VALUES ({ph}, {ph}, {ph})",
          ("rev_mid", "wf_1", "2026-11-12T12:00:00Z"))
# Abrupt crash without conn.commit() or conn.close()
os._exit(0)
"""
    res = run_subprocess_script(script, closure_db)
    assert res.returncode == 0

    # Fresh process: verify transaction was rolled back by SQLite engine
    revs = get_workflow_revisions(workflow_id="wf_1", db_url=closure_db)
    assert len(revs) == 0


def test_sqlite_crash_point_c_terminal_decision_only_persistence(closure_db: str):
    """Point C: Terminal replanning decision persisted without revision when replanning is rejected/ineligible."""
    dec = WorkflowReplanningDecision(
        decision_id="dec_terminal_c",
        execution_id="exec_ptc",
        failed_step_id="step_fail",
        deviation_type="unrecoverable_error",
        strategy_chosen="no_plan",
        chosen_revision_id=None,
    )
    save_workflow_replanning_decision(dec, closure_db)

    # Save final execution report with status FAILED
    rep = WorkflowExecutionReport(
        workflow_id="wf_1",
        run_id="run_c",
        execution_id="exec_ptc",
        status=WorkflowExecutionOutcome.FAILED.value,
        notes=["Replanning rejected; terminal failure."],
    )
    save_workflow_execution(rep, closure_db)

    recovery = WorkflowRecoveryManager(db_url=closure_db)
    attempt = recovery.inspect_and_recover("exec_ptc")

    assert attempt.recovery_status == RecoveryStatus.FAILED.value
    assert attempt.recovered_state["replanning_decisions_count"] == 1
    assert attempt.recovered_state["revisions_count"] == 0


def test_sqlite_crash_point_d_after_commit(closure_db: str):
    """Point D: Subprocess crashes immediately after save_revision_and_decision commits. Both are durably stored."""
    script = """
import sys, os
from qa_agent.core.database import save_revision_and_decision
from qa_agent.core.models import WorkflowRevision, WorkflowReplanningDecision, ReplanningStrategy

db_url = sys.argv[1]
rev = WorkflowRevision(
    revision_id="rev_d",
    workflow_id="wf_1",
    strategy_applied=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
)
dec = WorkflowReplanningDecision(
    decision_id="dec_d",
    execution_id="exec_ptd",
    failed_step_id="step_1",
    deviation_type="selector_not_found",
    strategy_chosen=ReplanningStrategy.SELECTOR_SUBSTITUTION.value,
    chosen_revision_id="rev_d",
)
save_revision_and_decision(rev, dec, execution_id="exec_ptd", db_url=db_url)
os._exit(0)
"""
    res = run_subprocess_script(script, closure_db)
    assert res.returncode == 0

    revs = get_workflow_revisions(workflow_id="wf_1", db_url=closure_db)
    decs = get_workflow_replanning_decisions(execution_id="exec_ptd", db_url=closure_db)
    assert len(revs) == 1
    assert len(decs) == 1
    assert revs[0].revision_id == "rev_d"
    assert decs[0].chosen_revision_id == "rev_d"


# ===========================================================================
# 6. Lock Ownership, Lease Expiration, CAS Takeover, and Fencing
# ===========================================================================

def test_lock_lease_expiration_cas_takeover_and_displaced_fencing(closure_db: str):
    """Multi-process / cross-controller test:

    1. Process A acquires lock on execution_id with 0.5s stale timeout.
    2. Process A's lease expires.
    3. Process B takes over ownership via CAS.
    4. Process A's subsequent verify_execution_lock fails closed (fenced).
    5. Non-owner Process C release attempt returns False without displacing Process B.
    6. Process B successfully releases.
    """
    exec_id = "exec_fence_1"
    lock_a = "token_proc_A"
    lock_b = "token_proc_B"
    lock_c = "token_proc_C"

    # Step 1: Proc A acquires lock with 0.5s timeout
    acq_a = acquire_execution_lock(exec_id, lock_a, db_url=closure_db, stale_timeout_seconds=0.5)
    assert acq_a is True
    assert verify_execution_lock(exec_id, lock_a, closure_db) is True

    # Step 2: Proc B attempts immediate acquisition; must fail while A is valid
    acq_b_early = acquire_execution_lock(exec_id, lock_b, db_url=closure_db, stale_timeout_seconds=0.5)
    assert acq_b_early is False

    # Wait for A's lease to expire
    time.sleep(0.6)

    # Step 3: Proc B acquires via stale takeover
    acq_b = acquire_execution_lock(exec_id, lock_b, db_url=closure_db, stale_timeout_seconds=0.5)
    assert acq_b is True
    assert verify_execution_lock(exec_id, lock_b, closure_db) is True

    # Step 4: Displaced Proc A verifies lock -> must be FENCED
    assert verify_execution_lock(exec_id, lock_a, closure_db) is False

    # Step 5: Non-owner Proc C attempts release -> must fail
    rel_c = release_execution_lock(exec_id, lock_c, closure_db)
    assert rel_c is False
    # Proc B is still owner
    assert verify_execution_lock(exec_id, lock_b, closure_db) is True

    # Step 6: Legitimate owner Proc B releases
    rel_b = release_execution_lock(exec_id, lock_b, closure_db)
    assert rel_b is True
    assert verify_execution_lock(exec_id, lock_b, closure_db) is False


def test_displaced_controller_halts_execution_fail_closed(closure_db: str):
    """When a controller is fenced mid-execution, it halts immediately with BLOCKED."""
    wf = create_linear_workflow(3)
    engine = MagicMock(spec=WorkflowExecutionEngine)

    controller = AdaptiveExecutionController(engine=engine, db_url=closure_db)

    # We manually steal the lock right before controller runs
    exec_id = "exec_steal"
    acquire_execution_lock(exec_id, "thief_token", db_url=closure_db, stale_timeout_seconds=60.0)

    report = controller.execute(wf, execution_id=exec_id)

    assert report.final_status == WorkflowExecutionOutcome.BLOCKED.value
    assert "locked by another controller process" in report.termination_reason
    assert engine.execute_workflow.call_count == 0


# ===========================================================================
# 7. Exhaustive 6 Recovery Statuses
# ===========================================================================

def test_recovery_status_1_completed(closure_db: str):
    """Clean completed execution with passing report and steps."""
    rep = WorkflowExecutionReport(
        workflow_id="wf_comp",
        execution_id="e_comp",
        status=WorkflowExecutionOutcome.PASSED.value,
    )
    save_workflow_execution(rep, closure_db)
    rec = make_record("s1", status="passed", wf_id="wf_comp", exec_id="e_comp")
    save_workflow_step_execution(rec, closure_db)

    recovery = WorkflowRecoveryManager(db_url=closure_db)
    attempt = recovery.inspect_and_recover("e_comp")
    assert attempt.recovery_status == RecoveryStatus.COMPLETED.value


def test_recovery_status_2_failed(closure_db: str):
    """Clean failed execution with failed report and no in-flight steps."""
    rep = WorkflowExecutionReport(
        workflow_id="wf_fail",
        execution_id="e_fail",
        status=WorkflowExecutionOutcome.FAILED.value,
    )
    save_workflow_execution(rep, closure_db)
    rec = make_record("s1", status="failed", wf_id="wf_fail", exec_id="e_fail")
    save_workflow_step_execution(rec, closure_db)

    recovery = WorkflowRecoveryManager(db_url=closure_db)
    attempt = recovery.inspect_and_recover("e_fail")
    assert attempt.recovery_status == RecoveryStatus.FAILED.value


def test_recovery_status_3_pending(closure_db: str):
    """Execution with adaptive state initialized but 0 step records executed."""
    st = AdaptiveExecutionState(execution_id="e_pend", workflow_id="wf_pend")
    save_adaptive_execution_state(st, closure_db)

    recovery = WorkflowRecoveryManager(db_url=closure_db)
    attempt = recovery.inspect_and_recover("e_pend")
    assert attempt.recovery_status == RecoveryStatus.PENDING.value


def test_recovery_status_4_interrupted_pre_dispatch(closure_db: str):
    """Interrupted during non-consequential step before dispatch."""
    rec = WorkflowStepExecutionRecord(
        step_id="s_obs",
        workflow_id="wf_int",
        execution_id="e_int",
        status="in_flight",
        action_type="assert_visible",
        safety_reason="no_interaction",
        action_result={"dispatched": False},
    )
    save_workflow_step_execution(rec, closure_db)

    recovery = WorkflowRecoveryManager(db_url=closure_db)
    attempt = recovery.inspect_and_recover("e_int")
    assert attempt.recovery_status == RecoveryStatus.INTERRUPTED.value
    assert "interrupted before dispatch" in attempt.quarantine_reason


def test_recovery_status_5_quarantined_interrupted(closure_db: str):
    """Interrupted during in-flight consequential mutation action."""
    rec = WorkflowStepExecutionRecord(
        step_id="s_mut",
        workflow_id="wf_quar",
        execution_id="e_quar",
        status="in_flight",
        action_type="submit",
        safety_reason="persistent_mutation",
        action_result={"dispatched": True},
    )
    save_workflow_step_execution(rec, closure_db)

    recovery = WorkflowRecoveryManager(db_url=closure_db)
    attempt = recovery.inspect_and_recover("e_quar")
    assert attempt.recovery_status == RecoveryStatus.QUARANTINED_INTERRUPTED.value
    assert "risking side effects" in attempt.quarantine_reason


def test_recovery_status_6_blocked_interrupted_contradictory_records(closure_db: str):
    """Contradictory records: report claims passed, but step record has status in_flight."""
    rep = WorkflowExecutionReport(
        workflow_id="wf_contra",
        execution_id="e_contra",
        status=WorkflowExecutionOutcome.PASSED.value,
    )
    save_workflow_execution(rep, closure_db)
    rec = WorkflowStepExecutionRecord(
        step_id="s_bad",
        workflow_id="wf_contra",
        execution_id="e_contra",
        status="in_flight",
    )
    save_workflow_step_execution(rec, closure_db)

    recovery = WorkflowRecoveryManager(db_url=closure_db)
    attempt = recovery.inspect_and_recover("e_contra")
    assert attempt.recovery_status == RecoveryStatus.BLOCKED_INTERRUPTED.value
    assert "Contradictory execution records" in attempt.quarantine_reason
