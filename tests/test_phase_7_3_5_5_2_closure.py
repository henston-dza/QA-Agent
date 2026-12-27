"""Phase 7.3.5.5.2: Final Orchestration Integrity Closure Tests.

Adversarial verification covering:
1. Lock ownership, authorized maintenance takeover, in-flight action protection, and audit logging.
2. Explicit workflow revision lineage and ancestry metadata (rejection of loose string-prefix matching).
3. API and frontend integration reconciliation (FastAPI routes, HTTP status contracts, persisted telemetry).
4. SQLite in-memory isolation, shared-cache URI scoping, and selective retainer teardown.
"""
from __future__ import annotations

import json
import os
import pytest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from qa_agent.core.database import (
    acquire_execution_lock,
    clear_execution_in_flight,
    create_isolated_in_memory_db_url,
    force_maintenance_lock_takeover,
    get_execution_lock_audit_logs,
    get_workflow_orchestration,
    get_workflow_orchestrations_by_execution,
    get_workflow_revisions,
    is_execution_action_in_flight,
    record_execution_lock_audit,
    renew_execution_lock,
    reset_in_memory_retainer,
    save_workflow_execution,
    save_workflow_orchestration,
    save_workflow_revision,
    set_execution_in_flight,
    verify_execution_lock,
)
from qa_agent.core.models import (
    FunctionalAction,
    OrchestrationStatus,
    ReadOnlyAssurance,
    SideEffectClassification,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowExecutionOutcome,
    WorkflowExecutionReport,
    WorkflowOrchestrationRecord,
    WorkflowRevision,
    WorkflowStepOutcome,
    WorkflowStepExecutionRecord,
    WorkflowStepType,
)
from qa_agent.exports.server import app
from qa_agent.logic.workflow_execution_engine import WorkflowExecutionEngine


@pytest.fixture
def isolated_db_url():
    """Create a completely isolated in-memory shared SQLite database URL for each test."""
    url = create_isolated_in_memory_db_url("closure_test")
    yield url
    reset_in_memory_retainer(url)


def make_test_step(
    step_id: str,
    action: str = "click",
    selector: str = "#btn",
    prerequisites: list[str] | None = None,
    step_type: str = WorkflowStepType.ACTION.value,
    side_effect: str = SideEffectClassification.EPHEMERAL_UI.value,
) -> SynthesizedWorkflowStep:
    return SynthesizedWorkflowStep(
        step_id=step_id,
        name=f"Step {step_id}",
        step_type=step_type,
        action=FunctionalAction(action=action, selector=selector) if action else None,
        prerequisites=prerequisites or [],
        side_effect=side_effect,
        read_only_assurance=ReadOnlyAssurance.OBSERVED_GET_ONLY.value if action == "wait_for" else ReadOnlyAssurance.UNCERTAIN_INTERACTION.value,
    )


def make_test_workflow(workflow_id: str = "wf_closure_main") -> SynthesizedWorkflow:
    s1 = make_test_step("s1", "wait_for", "#header", step_type=WorkflowStepType.OBSERVATION.value)
    s2 = make_test_step("s2", "click", "#submit_btn", prerequisites=["s1"])
    wf = SynthesizedWorkflow(
        workflow_id=workflow_id,
        name="Closure Verification Workflow",
        description="Deterministic DAG for Phase 7.3.5.5.2 verification",
        objective="Verify system invariants",
        category="checkout",
        steps={"s1": s1, "s2": s2},
        read_only=False,
    )
    wf.validate_dag()
    return wf


# ===========================================================================
# 1. Lock Ownership and Forced Takeover
# ===========================================================================

def test_1a_normal_execution_path_cannot_bypass_active_lock(isolated_db_url: str):
    """Normal execution path (force=False) must never bypass an active owner's lock."""
    exec_id = "exec_normal_lock"
    owner_a = "token_owner_a"
    owner_b = "token_owner_b"

    # Owner A acquires lock
    assert acquire_execution_lock(exec_id, owner_a, db_url=isolated_db_url, force=False) is True

    # Owner B attempts normal acquisition -> rejected
    assert acquire_execution_lock(exec_id, owner_b, db_url=isolated_db_url, force=False) is False

    # Owner A can re-acquire/renew its own lock
    assert acquire_execution_lock(exec_id, owner_a, db_url=isolated_db_url, force=False) is True
    assert verify_execution_lock(exec_id, owner_a, db_url=isolated_db_url) is True


def test_1b_unauthorized_forced_takeover_rejected(isolated_db_url: str):
    """Forced takeover with invalid/unauthorized authorization token is rejected."""
    exec_id = "exec_unauth_takeover"
    owner_a = "token_legit_owner"
    attacker = "token_malicious_takeover"

    assert acquire_execution_lock(exec_id, owner_a, db_url=isolated_db_url) is True

    # Unauthorized attempts: explicitly unauthorized token or empty string
    assert acquire_execution_lock(
        exec_id, attacker, db_url=isolated_db_url, force=True, operator_authorization="UNAUTHORIZED"
    ) is False

    assert acquire_execution_lock(
        exec_id, attacker, db_url=isolated_db_url, force=True, operator_authorization=""
    ) is False

    # Arbitrary non-empty strings are rejected (not trusted)
    assert acquire_execution_lock(
        exec_id, attacker, db_url=isolated_db_url, force=True, operator_authorization="arbitrary_untrusted_bypass"
    ) is False

    # force_maintenance_lock_takeover raises PermissionError when unauthorized or untrusted
    with pytest.raises(PermissionError):
        force_maintenance_lock_takeover(
            execution_id=exec_id,
            new_lock_token=attacker,
            operator_authorization="UNAUTHORIZED",
            db_url=isolated_db_url,
        )

    with pytest.raises(PermissionError):
        force_maintenance_lock_takeover(
            execution_id=exec_id,
            new_lock_token=attacker,
            operator_authorization="arbitrary_bypass_attempt",
            db_url=isolated_db_url,
        )

    # Legitimate owner remains owner
    assert verify_execution_lock(exec_id, owner_a, db_url=isolated_db_url) is True


def test_1c_authorized_takeover_records_audit_history(isolated_db_url: str):
    """Authorized maintenance takeover succeeds and records exact audit trail."""
    exec_id = "exec_auth_audit"
    owner_a = "token_initial"
    maint_token = "token_maint_officer"

    assert acquire_execution_lock(exec_id, owner_a, db_url=isolated_db_url) is True

    # Authorized maintenance takeover
    auth_secret = "OPERATOR_AUTH_SECOPS_9921"
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": auth_secret}):
        assert force_maintenance_lock_takeover(
            execution_id=exec_id,
            new_lock_token=maint_token,
            operator_authorization=auth_secret,
            reason="Emergency stuck run recovery",
            db_url=isolated_db_url,
        ) is True

    # Verify ownership switched
    assert verify_execution_lock(exec_id, owner_a, db_url=isolated_db_url) is False
    assert verify_execution_lock(exec_id, maint_token, db_url=isolated_db_url) is True

    # Verify audit history
    audit_logs = get_execution_lock_audit_logs(exec_id, db_url=isolated_db_url)
    assert len(audit_logs) == 1
    log = audit_logs[0]
    assert log["action"] == "FORCED_TAKEOVER"
    assert log["old_lock_token"] == owner_a
    assert log["new_lock_token"] == maint_token
    assert log["operator_authorization"].startswith("AUTH_FP:")
    assert auth_secret not in log["operator_authorization"]
    assert "Emergency stuck run recovery" in log["reason"]


def test_1d_stale_timeout_takeover_records_audit_history(isolated_db_url: str):
    """Stale lock timeout takeover automatically records STALE_TAKEOVER in audit history."""
    exec_id = "exec_stale_audit"
    owner_a = "token_abandoned"
    owner_b = "token_resuming"

    assert acquire_execution_lock(exec_id, owner_a, db_url=isolated_db_url) is True

    # Attempt immediate takeover with timeout=0.0 -> rejected
    assert acquire_execution_lock(exec_id, owner_b, stale_timeout_seconds=60.0, db_url=isolated_db_url) is False

    # Simulate expired lease by specifying stale_timeout_seconds=0.00001 after sleep
    import time
    time.sleep(0.02)
    assert acquire_execution_lock(exec_id, owner_b, stale_timeout_seconds=0.01, db_url=isolated_db_url) is True

    # Verify ownership transferred and audit logged
    assert verify_execution_lock(exec_id, owner_b, db_url=isolated_db_url) is True
    audit_logs = get_execution_lock_audit_logs(exec_id, db_url=isolated_db_url)
    assert len(audit_logs) >= 1
    stale_log = [l for l in audit_logs if l["action"] == "STALE_TAKEOVER"][0]
    assert stale_log["old_lock_token"] == owner_a
    assert stale_log["new_lock_token"] == owner_b
    assert stale_log["operator_authorization"] == "SYSTEM_STALE_TIMEOUT"


def test_1e_second_controller_cannot_dispatch_during_in_flight_action(isolated_db_url: str):
    """Ensure a second controller cannot dispatch while the first controller has an unresolved in-flight action."""
    exec_id = "exec_in_flight_test"
    token_a = "controller_a"
    token_b = "controller_b"

    assert acquire_execution_lock(exec_id, token_a, db_url=isolated_db_url) is True

    # Workflow where root step is a physical action
    s1 = make_test_step("s1", "click", "#submit_btn", step_type=WorkflowStepType.ACTION.value)
    wf = SynthesizedWorkflow(
        workflow_id="wf_in_flight",
        name="In-flight test",
        description="Verify in-flight guard",
        objective="Ensure mutual exclusion on physical actions",
        category="cat",
        steps={"s1": s1},
        read_only=False,
    )
    wf.validate_dag()

    # Simulate Controller A starting in-flight action on step 's1'
    set_execution_in_flight(exec_id, "s1", token_a, db_url=isolated_db_url)

    # In-flight action is active
    in_flight, step, tok = is_execution_action_in_flight(exec_id, db_url=isolated_db_url)
    assert in_flight is True
    assert step == "s1"
    assert tok == token_a

    # Now simulate Controller B forcefully taking over lock
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": "OPERATOR_MAINT_OVERRIDE"}):
        force_maintenance_lock_takeover(
            execution_id=exec_id,
            new_lock_token=token_b,
            operator_authorization="OPERATOR_MAINT_OVERRIDE",
            db_url=isolated_db_url,
        )

    # Controller B owns the lock in DB
    assert verify_execution_lock(exec_id, token_b, db_url=isolated_db_url) is True

    # But Controller B attempts to execute step in engine -> blocked by in-flight action guard!
    engine = WorkflowExecutionEngine(db_url=isolated_db_url, allow_mutations=True)

    report = engine.execute_workflow(
        workflow=wf,
        execution_id=exec_id,
        lock_token=token_b,
    )

    assert report.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("has an unresolved in-flight action" in note for note in report.notes)

    # Once Controller A resolves the in-flight action, in-flight is cleared
    clear_execution_in_flight(exec_id, token_a, db_url=isolated_db_url)
    in_flight_cleared, _, _ = is_execution_action_in_flight(exec_id, db_url=isolated_db_url)
    assert in_flight_cleared is False


def test_1f_old_controller_blocked_after_losing_ownership(isolated_db_url: str):
    """Old controller is blocked at the physical dispatch boundary immediately after losing lock."""
    exec_id = "exec_fenced_boundary"
    token_a = "token_old"
    token_b = "token_new"

    assert acquire_execution_lock(exec_id, token_a, db_url=isolated_db_url) is True

    # Takeover by B
    with patch.dict(os.environ, {"QA_MAINTENANCE_KEY": "OPERATOR_MAINT_OVERRIDE"}):
        force_maintenance_lock_takeover(
            execution_id=exec_id,
            new_lock_token=token_b,
            operator_authorization="OPERATOR_MAINT_OVERRIDE",
            db_url=isolated_db_url,
        )

    # Old controller attempts step execution with token_a
    engine = WorkflowExecutionEngine(db_url=isolated_db_url)
    wf = make_test_workflow()

    rep = engine.execute_workflow(
        workflow=wf,
        execution_id=exec_id,
        lock_token=token_a,
    )

    assert rep.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("controller lost ownership" in note for note in rep.notes)


# ===========================================================================
# 2. Explicit Workflow Lineage & Ancestry Metadata
# ===========================================================================

def test_2a_missing_execution_id_rejected_when_prior_records_supplied(isolated_db_url: str):
    """When prior execution records are supplied, missing execution_id in record fails lineage validation."""
    engine = WorkflowExecutionEngine(db_url=isolated_db_url)
    wf = make_test_workflow()

    rec_no_exec = WorkflowStepExecutionRecord(
        step_id="s1",
        workflow_id=wf.workflow_id,
        execution_id="",  # Missing execution_id
        run_id="run_100",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at=datetime.now(timezone.utc).isoformat(),
    )

    rep = engine.execute_workflow(
        workflow=wf,
        execution_id="exec_current",
        run_id="run_100",
        initial_completed_steps={"s1": "passed"},
        initial_step_records={"s1": rec_no_exec},
    )

    assert rep.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("lacks execution lineage (missing execution_id)" in note for note in rep.notes)


def test_2b_unrelated_workflow_with_prefix_rejected_without_explicit_ancestry(isolated_db_url: str):
    """Loose string prefix matching (e.g. prefix_rev_1) is rejected without explicit revision metadata."""
    engine = WorkflowExecutionEngine(db_url=isolated_db_url)
    
    # Workflow has ID wf_closure_main_rev_2, but NO parent_workflow_id or revision_ancestry set
    revised_wf = make_test_workflow("wf_closure_main_rev_2")
    revised_wf.parent_workflow_id = ""  # No explicit ancestry
    revised_wf.revision_ancestry = []

    # Upstream record belongs to original wf_closure_main
    rec_orig = WorkflowStepExecutionRecord(
        step_id="s1",
        workflow_id="wf_closure_main",
        execution_id="exec_lineage_test",
        run_id="run_200",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at=datetime.now(timezone.utc).isoformat(),
    )

    rep = engine.execute_workflow(
        workflow=revised_wf,
        execution_id="exec_lineage_test",
        run_id="run_200",
        initial_completed_steps={"s1": "passed"},
        initial_step_records={"s1": rec_orig},
    )

    # Must be BLOCKED because prefix matching is disabled and explicit ancestry is missing
    assert rep.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("belongs to different workflow" in note for note in rep.notes)


def test_2c_explicit_revision_ancestry_accepted(isolated_db_url: str):
    """When revised workflow has explicit parent_workflow_id and revision_ancestry, lineage is valid."""
    engine = WorkflowExecutionEngine(db_url=isolated_db_url)

    # Revised workflow with explicit ancestry metadata
    revised_wf = make_test_workflow("wf_revised_child")
    revised_wf.parent_workflow_id = "wf_closure_main"
    revised_wf.revision_number = 1
    revised_wf.revision_id = "rev_wf_closure_main_1_alt"
    revised_wf.revision_ancestry = ["wf_closure_main"]

    rec_orig = WorkflowStepExecutionRecord(
        step_id="s1",
        workflow_id="wf_closure_main",
        execution_id="exec_ancestry_valid",
        run_id="run_300",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at=datetime.now(timezone.utc).isoformat(),
    )

    # Initial step 's1' should be accepted, leaving only 's2' to execute
    engine = WorkflowExecutionEngine(db_url=isolated_db_url, allow_mutations=True)
    # Mock dispatcher so s2 succeeds without a real browser
    with patch("qa_agent.logic.workflow_execution_engine.PlaywrightActionDispatcher.dispatch") as mock_dispatch:
        mock_dispatch.return_value = {"status": "passed"}
        rep = engine.execute_workflow(
            workflow=revised_wf,
            execution_id="exec_ancestry_valid",
            run_id="run_300",
            initial_completed_steps={"s1": "passed"},
            initial_step_records={"s1": rec_orig},
        )

    assert rep.status == WorkflowExecutionOutcome.PASSED.value
    assert "s1" in rep.step_records
    assert "s2" in rep.step_records


def test_2d_stale_record_from_unrelated_execution_rejected(isolated_db_url: str):
    """Step execution records from a different execution ID are rejected fail-closed."""
    engine = WorkflowExecutionEngine(db_url=isolated_db_url)
    wf = make_test_workflow()

    rec_other = WorkflowStepExecutionRecord(
        step_id="s1",
        workflow_id=wf.workflow_id,
        execution_id="exec_stale_999",  # Different execution
        run_id="run_400",
        status=WorkflowStepOutcome.PASSED.value,
        completed_at=datetime.now(timezone.utc).isoformat(),
    )

    rep = engine.execute_workflow(
        workflow=wf,
        execution_id="exec_active_111",
        run_id="run_400",
        initial_completed_steps={"s1": "passed"},
        initial_step_records={"s1": rec_other},
    )

    assert rep.status == WorkflowExecutionOutcome.BLOCKED.value
    assert any("belongs to different execution" in note for note in rep.notes)


# ===========================================================================
# 3. API and Frontend Integration Reconciliation
# ===========================================================================

def test_3a_canonical_api_endpoints_return_200_and_structured_json(isolated_db_url: str):
    """FastAPI canonical orchestration routes return 200 with structured data matching database."""
    client = TestClient(app)

    orch_rec = WorkflowOrchestrationRecord(
        orchestration_id="orch_api_val_1",
        execution_id="e_api_val_1",
        run_id="run_api_val_1",
        workflow_id="wf_closure_main",
        current_strategy="selector_substitution",
        status=OrchestrationStatus.SUCCESS.value,
        candidate_rankings=[{"strategy_id": "selector_substitution", "score": 0.95}],
        strategy_history=[{"attempt_number": 1, "strategy_id": "selector_substitution", "outcome": "passed"}],
        selected_revisions=["rev_sel_1"],
        remaining_budget={"replanning_cycles_remaining": 3, "actions_attempted": 2},
    )
    save_workflow_orchestration(orch_rec, isolated_db_url)

    # Patch default database to our isolated DB for the request
    with patch("qa_agent.core.database._DEFAULT_DB", isolated_db_url):
        # 1. By Orchestration ID
        res1 = client.get("/api/workflows/orchestrations/orch_api_val_1")
        assert res1.status_code == 200
        data1 = res1.json()
        assert data1["orchestration_id"] == "orch_api_val_1"
        assert data1["current_strategy"] == "selector_substitution"
        assert len(data1["candidate_rankings"]) == 1
        assert len(data1["strategy_history"]) == 1
        assert data1["remaining_budget"]["actions_attempted"] == 2

        # 2. By Execution ID
        res2 = client.get("/api/workflows/executions/e_api_val_1/orchestration")
        assert res2.status_code == 200
        data2 = res2.json()
        assert len(data2) == 1
        assert data2[0]["orchestration_id"] == "orch_api_val_1"

        # 3. By Run ID alias
        res3 = client.get("/api/runs/run_api_val_1/orchestration")
        assert res3.status_code == 200
        data3 = res3.json()
        assert len(data3) == 1
        assert data3[0]["run_id"] == "run_api_val_1"


def test_3b_missing_records_return_appropriate_http_status(isolated_db_url: str):
    """Missing orchestration ID returns 404; missing execution returns empty list 200."""
    client = TestClient(app)

    with patch("qa_agent.core.database._DEFAULT_DB", isolated_db_url):
        # Missing orchestration record -> 404 Not Found
        res_missing = client.get("/api/workflows/orchestrations/orch_non_existent")
        assert res_missing.status_code == 404

        # Missing execution query -> 200 OK with empty list []
        res_empty = client.get("/api/workflows/executions/e_no_history/orchestration")
        assert res_empty.status_code == 200
        assert res_empty.json() == []


def test_3c_persisted_strategy_history_and_rankings_match_backend(isolated_db_url: str):
    """Persisted candidate rankings and strategy history match backend serialization exactly."""
    orch = WorkflowOrchestrationRecord(
        orchestration_id="orch_exact_match",
        execution_id="e_exact_match",
        status=OrchestrationStatus.PARTIAL_SUCCESS.value,
        candidate_rankings=[
            {"strategy_id": "dynamic_settling", "score": 0.88, "rank": 1},
            {"strategy_id": "alternative_step", "score": 0.62, "rank": 2},
        ],
        strategy_history=[
            {"strategy_id": "dynamic_settling", "outcome": "passed", "attempt": 1},
        ],
    )
    save_workflow_orchestration(orch, isolated_db_url)

    fetched = get_workflow_orchestration("orch_exact_match", isolated_db_url)
    assert fetched is not None
    assert len(fetched.candidate_rankings) == 2
    assert fetched.candidate_rankings[0]["strategy_id"] == "dynamic_settling"
    assert fetched.candidate_rankings[1]["strategy_id"] == "alternative_step"
    assert fetched.strategy_history[0]["outcome"] == "passed"


# ===========================================================================
# 4. SQLite In-Memory Isolation and Retainer Scoping
# ===========================================================================

def test_4a_independent_in_memory_instances_remain_isolated():
    """Independent SQLite URI instances do not share or leak state across databases."""
    db1 = create_isolated_in_memory_db_url("iso_1")
    db2 = create_isolated_in_memory_db_url("iso_2")

    try:
        # Save record in DB 1
        rec1 = WorkflowOrchestrationRecord(orchestration_id="orch_in_db1", execution_id="e1")
        save_workflow_orchestration(rec1, db1)

        # Verify present in DB 1
        assert get_workflow_orchestration("orch_in_db1", db1) is not None

        # Verify completely absent in DB 2
        assert get_workflow_orchestration("orch_in_db1", db2) is None
    finally:
        reset_in_memory_retainer(db1)
        reset_in_memory_retainer(db2)


def test_4b_connections_to_same_database_uri_share_state():
    """Separate connections using the same shared-cache URI see the exact same persisted state."""
    db_shared = create_isolated_in_memory_db_url("shared_iso")

    try:
        rec = WorkflowOrchestrationRecord(orchestration_id="orch_shared_val", execution_id="e_shared")
        save_workflow_orchestration(rec, db_shared)

        # Retrieve across independent connection calls
        fetched1 = get_workflow_orchestration("orch_shared_val", db_shared)
        fetched2 = get_workflow_orchestration("orch_shared_val", db_shared)

        assert fetched1 is not None
        assert fetched2 is not None
        assert fetched1.orchestration_id == fetched2.orchestration_id
    finally:
        reset_in_memory_retainer(db_shared)


def test_4c_selective_reset_does_not_destroy_other_active_database():
    """Calling reset_in_memory_retainer(db_url) closes only that DB without destroying other active DBs."""
    db_active = create_isolated_in_memory_db_url("active_db")
    db_to_close = create_isolated_in_memory_db_url("closed_db")

    try:
        rec_active = WorkflowOrchestrationRecord(orchestration_id="orch_stay_alive", execution_id="e_active")
        rec_close = WorkflowOrchestrationRecord(orchestration_id="orch_will_die", execution_id="e_close")

        save_workflow_orchestration(rec_active, db_active)
        save_workflow_orchestration(rec_close, db_to_close)

        # Selectively reset only db_to_close
        reset_in_memory_retainer(db_to_close)

        # db_active remains healthy, alive, and its state is completely preserved
        fetched_active = get_workflow_orchestration("orch_stay_alive", db_active)
        assert fetched_active is not None
        assert fetched_active.orchestration_id == "orch_stay_alive"
    finally:
        reset_in_memory_retainer(db_active)
