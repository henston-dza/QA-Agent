"""Unit and Integration tests for Phase 7.3.4 FastAPI Workflow Execution Endpoints.

Verifies:
- POST /api/workflows/execute initiates workflow execution, returns report summary.
- GET /api/workflows/executions/{execution_id} retrieves persisted execution record.
- GET /api/workflows/executions/{execution_id}/steps retrieves step execution records.
- GET /api/workflows/executions/{execution_id}/report retrieves full execution report with steps.
- Proper 400 and 404 HTTP status code handling for malformed inputs or missing records.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from qa_agent.core.database import (
    save_workflow_execution,
    save_workflow_step_execution,
)
from qa_agent.core.models import (
    FunctionalAction,
    ReadOnlyAssurance,
    SideEffectClassification,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowExecutionOutcome,
    WorkflowExecutionReport,
    WorkflowStepExecutionRecord,
    WorkflowStepOutcome,
    WorkflowStepType,
)
from qa_agent.exports.server import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    test_db = f"sqlite:///{tmp_path / 'api_test.db'}"
    monkeypatch.setenv("QA_DATABASE_URL", test_db)
    return TestClient(app)


def test_post_workflows_execute_invalid_body(client):
    """POST /api/workflows/execute returns 400 when body lacks valid workflow."""
    res1 = client.post("/api/workflows/execute", json={})
    assert res1.status_code == 400
    assert "'workflow' dictionary is required" in res1.json()["detail"]

    res2 = client.post("/api/workflows/execute", json={"workflow": "not-a-dict"})
    assert res2.status_code == 400


def test_get_workflow_execution_not_found(client):
    """GET /api/workflows/executions/{id} returns 404 when record does not exist."""
    res = client.get("/api/workflows/executions/non_existent_exec_999")
    assert res.status_code == 404
    assert "not found" in res.json()["detail"].lower()


def test_get_workflow_execution_invalid_id(client):
    """GET /api/workflows/executions/{id} returns 400 when execution_id contains invalid characters."""
    res = client.get("/api/workflows/executions/invalid@id!#")
    assert res.status_code == 400
    assert "invalid execution_id" in res.json()["detail"].lower()


def test_get_workflow_execution_and_steps_roundtrip(client):
    """Seed execution and step records in DB; verify GET endpoints return correct payloads."""
    exec_id = "exec_api_001"
    run_id = "run_api_001"

    report = WorkflowExecutionReport(
        workflow_id="wf_info_001",
        run_id=run_id,
        execution_id=exec_id,
        status=WorkflowExecutionOutcome.PASSED.value,
        total_steps=2,
        executed_steps=2,
        passed_steps=2,
        duration_ms=88.5,
        execution_order=["s1", "s2"],
        summary={"total_steps": 2, "passed_steps": 2, "final_outcome": "passed"},
    )
    save_workflow_execution(report)

    step1 = WorkflowStepExecutionRecord(
        step_id="s1",
        workflow_id="wf_info_001",
        run_id=run_id,
        execution_id=exec_id,
        step_type=WorkflowStepType.NAVIGATION.value,
        action_type="navigate",
        status=WorkflowStepOutcome.PASSED.value,
        duration_ms=40.0,
    )
    step2 = WorkflowStepExecutionRecord(
        step_id="s2",
        workflow_id="wf_info_001",
        run_id=run_id,
        execution_id=exec_id,
        step_type=WorkflowStepType.OBSERVATION.value,
        action_type="assert_visible",
        status=WorkflowStepOutcome.PASSED.value,
        duration_ms=48.5,
    )
    save_workflow_step_execution(step1)
    save_workflow_step_execution(step2)

    # 1. Retrieve execution record
    res_exec = client.get(f"/api/workflows/executions/{exec_id}")
    assert res_exec.status_code == 200
    data_exec = res_exec.json()
    assert data_exec["execution_id"] == exec_id
    assert data_exec["workflow_id"] == "wf_info_001"
    assert data_exec["status"] == "passed"
    assert data_exec["passed_steps"] == 2

    # 2. Retrieve step records
    res_steps = client.get(f"/api/workflows/executions/{exec_id}/steps")
    assert res_steps.status_code == 200
    data_steps = res_steps.json()
    assert len(data_steps) == 2
    step_ids = [s["step_id"] for s in data_steps]
    assert "s1" in step_ids
    assert "s2" in step_ids

    # 3. Retrieve full report
    res_report = client.get(f"/api/workflows/executions/{exec_id}/report")
    assert res_report.status_code == 200
    data_report = res_report.json()
    assert data_report["execution_id"] == exec_id
    assert "steps" in data_report
    assert len(data_report["steps"]) == 2


def test_post_workflows_execute_valid_payload(client, monkeypatch):
    """POST /api/workflows/execute executes a valid workflow definition and returns report."""
    step = SynthesizedWorkflowStep(
        step_id="step_api_1",
        name="Step 1",
        step_type=WorkflowStepType.OBSERVATION.value,
        action=FunctionalAction("assert_visible", selector="body"),
        prerequisites=[],
        side_effect=SideEffectClassification.NO_INTERACTION.value,
        read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    wf = SynthesizedWorkflow(
        workflow_id="wf_api_test",
        name="API Test Workflow",
        description="Testing via API",
        objective="Verify API execution",
        category="testing",
        steps={"step_api_1": step},
    )

    payload = {
        "workflow": wf.to_dict(),
        "url": "http://127.0.0.1:8080/test",
        "run_id": "run_api_post",
        "execution_id": "exec_api_post",
        "headless": True,
    }

    # Execute via API
    res = client.post("/api/workflows/execute", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["execution_id"] == "exec_api_post"
    assert data["workflow_id"] == "wf_api_test"
    assert data["status"] in ("passed", "inconclusive", "failed", "blocked")

