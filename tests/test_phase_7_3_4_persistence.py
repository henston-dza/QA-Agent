"""Unit tests for Phase 7.3.4 Workflow and Step Persistence.

Verifies:
- save_workflow_execution and get_workflow_execution roundtrip with full metrics.
- save_workflow_step_execution and get_workflow_step_executions roundtrip with pre/post-states.
- Step records saved incrementally during execution.
- Interruption recovery: persisted step records are durable even if execution abruptly halts.
- get_workflow_executions_for_run retrieves all workflows executed under a run_id.
"""
from __future__ import annotations

import tempfile
from pathlib import Path
import pytest

from qa_agent.core.database import (
    get_workflow_execution,
    get_workflow_executions_for_run,
    get_workflow_step_executions,
    save_workflow_execution,
    save_workflow_step_execution,
)
from qa_agent.core.models import (
    ApplicationState,
    WorkflowExecutionOutcome,
    WorkflowExecutionReport,
    WorkflowStepExecutionRecord,
    WorkflowStepOutcome,
    WorkflowStepType,
)


@pytest.fixture
def temp_db(tmp_path: Path) -> str:
    db_file = tmp_path / "test_workflows.db"
    return f"sqlite:///{db_file}"


def test_workflow_execution_roundtrip(temp_db: str):
    report = WorkflowExecutionReport(
        workflow_id="wf_info_001",
        run_id="run_pers_1",
        execution_id="exec_pers_1",
        status=WorkflowExecutionOutcome.PASSED.value,
        total_steps=3,
        executed_steps=3,
        passed_steps=3,
        duration_ms=125.4,
        started_at="2026-11-08T10:00:00Z",
        completed_at="2026-11-08T10:00:01Z",
        execution_order=["s1", "s2", "s3"],
        summary={"total_steps": 3, "passed_steps": 3, "final_outcome": "passed"},
        notes=["Completed normally"],
    )

    save_workflow_execution(report, db_url=temp_db)
    loaded = get_workflow_execution("exec_pers_1", db_url=temp_db)

    assert loaded is not None
    assert loaded["execution_id"] == "exec_pers_1"
    assert loaded["workflow_id"] == "wf_info_001"
    assert loaded["run_id"] == "run_pers_1"
    assert loaded["status"] == "passed"
    assert loaded["total_steps"] == 3
    assert loaded["passed_steps"] == 3
    assert loaded["execution_order"] == ["s1", "s2", "s3"]
    assert loaded["summary"]["final_outcome"] == "passed"
    assert loaded["notes"] == ["Completed normally"]


def test_workflow_step_execution_roundtrip(temp_db: str):
    pre_st = ApplicationState(
        url="http://127.0.0.1/page1",
        auth_status="unauthenticated",
        confidence=1.0,
        evidence=["login button present"],
        context_flags=["has_main"],
    )
    post_st = ApplicationState(
        url="http://127.0.0.1/page2",
        auth_status="unauthenticated",
        confidence=1.0,
        evidence=["login button present"],
        context_flags=["has_main", "has_table"],
    )

    rec = WorkflowStepExecutionRecord(
        step_id="step_nav",
        workflow_id="wf_info_001",
        run_id="run_pers_1",
        execution_id="exec_pers_1",
        step_type=WorkflowStepType.NAVIGATION.value,
        action_type="navigate",
        status=WorkflowStepOutcome.PASSED.value,
        duration_ms=45.2,
        started_at="2026-11-08T10:00:00Z",
        completed_at="2026-11-08T10:00:00.045Z",
        pre_state=pre_st,
        post_state=post_st,
        safety_decision="approved",
        safety_reason="Safe same-origin route",
        action_result={"status": "passed", "message": "Navigated to page2"},
        preconditions_evaluated=[{"condition_type": "url_matches", "passed": True}],
        postconditions_evaluated=[{"condition_type": "element_visible", "passed": True}],
        transition_verification={"status": "verified", "reason": "Route changed as expected"},
    )

    save_workflow_step_execution(rec, db_url=temp_db)
    steps = get_workflow_step_executions("exec_pers_1", db_url=temp_db)

    assert len(steps) == 1
    loaded_step = steps[0]
    assert loaded_step["step_id"] == "step_nav"
    assert loaded_step["workflow_id"] == "wf_info_001"
    assert loaded_step["status"] == "passed"
    assert loaded_step["safety_decision"] == "approved"
    assert loaded_step["pre_state"]["url"] == "http://127.0.0.1/page1"
    assert loaded_step["post_state"]["url"] == "http://127.0.0.1/page2"
    assert loaded_step["transition_verification"]["status"] == "verified"


def test_interrupted_execution_persistence(temp_db: str):
    """Simulate an abrupt process crash after step 1; ensure step 1 record is durably preserved."""
    rec1 = WorkflowStepExecutionRecord(
        step_id="step_1",
        workflow_id="wf_crash",
        run_id="run_crash",
        execution_id="exec_crash",
        step_type=WorkflowStepType.ACTION.value,
        action_type="click",
        status=WorkflowStepOutcome.PASSED.value,
    )
    save_workflow_step_execution(rec1, db_url=temp_db)

    # Abrupt interruption happens here — no workflow report saved yet
    steps = get_workflow_step_executions("exec_crash", db_url=temp_db)
    assert len(steps) == 1
    assert steps[0]["step_id"] == "step_1"
    assert steps[0]["status"] == "passed"

    # Execution record is not yet completed
    assert get_workflow_execution("exec_crash", db_url=temp_db) is None


def test_get_workflow_executions_for_run(temp_db: str):
    r1 = WorkflowExecutionReport(
        workflow_id="wf_1", run_id="shared_run", execution_id="e1", status="passed"
    )
    r2 = WorkflowExecutionReport(
        workflow_id="wf_2", run_id="shared_run", execution_id="e2", status="blocked"
    )
    r3 = WorkflowExecutionReport(
        workflow_id="wf_3", run_id="other_run", execution_id="e3", status="passed"
    )

    save_workflow_execution(r1, db_url=temp_db)
    save_workflow_execution(r2, db_url=temp_db)
    save_workflow_execution(r3, db_url=temp_db)

    execs = get_workflow_executions_for_run("shared_run", db_url=temp_db)
    assert len(execs) == 2
    exec_ids = {e["execution_id"] for e in execs}
    assert exec_ids == {"e1", "e2"}
