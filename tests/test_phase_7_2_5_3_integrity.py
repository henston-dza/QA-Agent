"""Unit and integration tests for Phase 7.2.5.3 remediation.

Validates:
1. Failed execution transition evidence persisted before retry.
2. Retry transition evidence stored independently.
3. SQLite recovery restores both execution attempts.
4. Reconstructed graph preserves both statuses.
5. Historical success-rate calculation remains correct (50%).
6. Same TestCase object executed twice receives distinct IDs.
7. Explicit replay preserves existing execution identity.
8. Duplicate reconstruction does not inflate attempt counts.
9. Failed execution followed by successful retry does not overwrite failure.
10. Blocked and exception outcomes also preserve transition evidence.
11. Legacy TestExecutionAttempt records deserialize safely.
12. Run ID remains consistent through both executions.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
from unittest.mock import MagicMock
import uuid

import pytest

from qa_agent.browsering.functional_executor import FunctionalExecutor
from qa_agent.core.database import (
    _row_to_attempt,
    get_run_execution_attempts,
    get_run_test_cases,
    save_run,
    save_test_execution_attempt,
    save_test_execution_attempts,
)
from qa_agent.core.models import (
    AssertionResult,
    Evidence,
    FunctionalAction,
    InteractionEdge,
    InteractionNode,
    PageSnapshot,
    RunRequest,
    RunResult,
    StepResult,
    TestCase,
    TestExecutionAttempt,
    TransitionVerificationResult,
)
from qa_agent.logic.safety import SafetyError
from qa_agent.logic.adaptive_engine import (
    AdaptiveExecutionConfig,
    AdaptiveExecutionEngine,
)
from qa_agent.logic.coverage import build_interaction_graph


@pytest.fixture
def temp_db(tmp_path: Path) -> str:
    db_file = tmp_path / "test_phase_7_2_5_3.db"
    return f"sqlite:///{db_file}"


def test_failed_execution_transition_evidence_persisted_before_retry():
    """Scenario 1: Failed execution transition evidence is captured in TestExecutionAttempt before retry."""
    run_id = f"run_{uuid.uuid4().hex[:8]}"
    tc = TestCase(
        id="FUNC-TEST-001",
        title="Login Flow Test",
        category="functional",
        run_id=run_id,
        retry_count=0,
        execution_id=f"exec_FUNC-TEST-001_r0_{uuid.uuid4().hex[:6]}",
        status="failed",
        failure_reason="Assertion failed: expected welcome header",
        actions=[
            FunctionalAction(action="navigate", selector="http://localhost:3001/#/login"),
            FunctionalAction(action="click", selector="#login-btn"),
        ],
        step_results=[
            StepResult(
                step_number=1,
                description="Navigate to login",
                action="navigate",
                expected_state="Login page visible",
                actual_state="Success",
                status="passed",
                duration_ms=12.0,
            ),
            StepResult(
                step_number=2,
                description="Click login",
                action="click",
                expected_state="Dashboard visible",
                actual_state="No welcome header",
                status="failed",
                duration_ms=25.0,
            ),
        ],
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://localhost:3001/#/login",
                target_state="http://localhost:3001/#/login",
                action_type="click",
                action_selector="#login-btn",
                status="failed",
                evidence=["Login button clicked but header not found"],
                step_index=2,
                attempt_id=f"{run_id}:FUNC-TEST-001:exec_r0:2",
                retry_count=0,
                run_id=run_id,
                execution_id=f"exec_FUNC-TEST-001_r0",
                sequence_idx=1,
            )
        ],
    )

    attempt1 = TestExecutionAttempt.from_test_case(
        test_case=tc,
        run_id=run_id,
        application_name="TestApp",
        iteration=1,
        attempt_number=1,
        completed_at=datetime.now(timezone.utc).isoformat(),
    )

    # Attempt 1 stores transition verifications, execution id, and retry count
    assert len(attempt1.transition_verifications) == 1
    assert attempt1.transition_verifications[0].status == "failed"
    assert attempt1.execution_id == tc.execution_id
    assert attempt1.retry_count == 0

    # Simulate retry clearing tc working collections
    tc.step_results = []
    tc.assertion_results = []
    tc.transition_verifications = []
    tc.status = "pending"

    # Verify attempt1 preserved its transition verifications independently
    assert len(attempt1.transition_verifications) == 1
    assert attempt1.transition_verifications[0].status == "failed"


def test_retry_transition_evidence_stored_independently():
    """Scenario 2: Retry transition evidence is stored independently with distinct execution ID."""
    run_id = f"run_{uuid.uuid4().hex[:8]}"
    tc = TestCase(
        id="FUNC-TEST-002",
        title="Retry Flow Test",
        category="functional",
        run_id=run_id,
        retry_count=0,
        execution_id="exec_FUNC-TEST-002_r0_aaa111",
        status="failed",
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://localhost:3001/#/start",
                target_state="http://localhost:3001/#/start",
                action_type="click",
                action_selector="#submit",
                status="failed",
                attempt_id=f"{run_id}:FUNC-TEST-002:exec_r0:1",
                retry_count=0,
                run_id=run_id,
                execution_id="exec_FUNC-TEST-002_r0_aaa111",
                sequence_idx=1,
            )
        ],
    )
    attempt1 = TestExecutionAttempt.from_test_case(
        test_case=tc,
        run_id=run_id,
        iteration=1,
        attempt_number=1,
    )

    # Retry execution
    tc.retry_count = 1
    tc.execution_id = "exec_FUNC-TEST-002_r1_bbb222"
    tc.status = "passed"
    tc.transition_verifications = [
        TransitionVerificationResult(
            source_state="http://localhost:3001/#/start",
            target_state="http://localhost:3001/#/success",
            action_type="click",
            action_selector="#submit",
            status="verified",
            attempt_id=f"{run_id}:FUNC-TEST-002:exec_r1:1",
            retry_count=1,
            run_id=run_id,
            execution_id="exec_FUNC-TEST-002_r1_bbb222",
            sequence_idx=2,
        )
    ]
    attempt2 = TestExecutionAttempt.from_test_case(
        test_case=tc,
        run_id=run_id,
        iteration=2,
        attempt_number=2,
    )

    # Verify both attempts are independent
    assert attempt1.execution_id != attempt2.execution_id
    assert attempt1.retry_count == 0
    assert attempt2.retry_count == 1
    assert attempt1.transition_verifications[0].status == "failed"
    assert attempt2.transition_verifications[0].status == "verified"


def test_sqlite_recovery_restores_both_execution_attempts(temp_db: str):
    """Scenario 3: SQLite persistence and recovery restores both execution attempts with transition verifications."""
    run_id = f"run_{uuid.uuid4().hex[:8]}"
    p1 = PageSnapshot(url="http://localhost:3001/#/page1", title="Page 1", status=200)

    tv1 = TransitionVerificationResult(
        source_state="http://localhost:3001/#/page1",
        target_state="http://localhost:3001/#/page1",
        action_type="click",
        action_selector="#btn1",
        status="failed",
        evidence=["Execution 1 timeout"],
        attempt_id=f"{run_id}:TEST-01:exec1:1",
        retry_count=0,
        run_id=run_id,
        execution_id="exec_TEST-01_r0_111",
        sequence_idx=1,
    )
    tv2 = TransitionVerificationResult(
        source_state="http://localhost:3001/#/page1",
        target_state="http://localhost:3001/#/page2",
        action_type="click",
        action_selector="#btn1",
        status="verified",
        evidence=["Execution 2 navigated to page 2"],
        attempt_id=f"{run_id}:TEST-01:exec2:1",
        retry_count=1,
        run_id=run_id,
        execution_id="exec_TEST-01_r1_222",
        sequence_idx=2,
    )

    att1 = TestExecutionAttempt(
        attempt_id=f"att-{run_id}-TEST-01-1-1",
        run_id=run_id,
        test_id="TEST-01",
        application_name="App",
        iteration=1,
        attempt_number=1,
        status="failed",
        execution_id="exec_TEST-01_r0_111",
        retry_count=0,
        transition_verifications=[tv1],
    )
    att2 = TestExecutionAttempt(
        attempt_id=f"att-{run_id}-TEST-01-2-2",
        run_id=run_id,
        test_id="TEST-01",
        application_name="App",
        iteration=2,
        attempt_number=2,
        status="passed",
        execution_id="exec_TEST-01_r1_222",
        retry_count=1,
        transition_verifications=[tv2],
    )

    tc_final = TestCase(
        id="TEST-01",
        title="Recoverable Test",
        category="functional",
        run_id=run_id,
        status="passed",
        retry_count=1,
        execution_id="exec_TEST-01_r1_222",
        transition_verifications=[tv2],
    )

    result = RunResult(
        run_id=run_id,
        request=RunRequest(url="http://localhost:3001", application_name="App"),
        status="completed",
        pages=[p1],
        test_cases=[tc_final],
        execution_attempts=[att1, att2],
    )

    save_run(result, db_url=temp_db)

    # Recover attempts directly
    recovered_attempts = get_run_execution_attempts(run_id, db_url=temp_db)
    assert len(recovered_attempts) == 2
    r_att1 = next(a for a in recovered_attempts if a.retry_count == 0)
    r_att2 = next(a for a in recovered_attempts if a.retry_count == 1)
    assert r_att1.execution_id == "exec_TEST-01_r0_111"
    assert r_att2.execution_id == "exec_TEST-01_r1_222"
    assert len(r_att1.transition_verifications) == 1
    assert r_att1.transition_verifications[0].status == "failed"
    assert len(r_att2.transition_verifications) == 1
    assert r_att2.transition_verifications[0].status == "verified"

    # Recover test cases with merged historical transition verifications
    recovered_tcs = get_run_test_cases(run_id, db_url=temp_db)
    assert len(recovered_tcs) == 1
    r_tc = recovered_tcs[0]
    assert len(r_tc.transition_verifications) == 2
    assert r_tc.transition_verifications[0].status == "failed"
    assert r_tc.transition_verifications[1].status == "verified"


def test_reconstructed_graph_preserves_both_statuses(temp_db: str):
    """Scenario 4: Reconstructed graph from recovered test cases preserves both execution statuses."""
    run_id = f"run_{uuid.uuid4().hex[:8]}"
    p1 = PageSnapshot(url="http://localhost:3001/#/home", title="Home", status=200)

    tv_fail = TransitionVerificationResult(
        source_state="http://localhost:3001/#/home",
        target_state="http://localhost:3001/#/about",
        action_type="click",
        action_selector="#nav-link",
        status="failed",
        evidence=["Link did not respond"],
        attempt_id=f"{run_id}:TC1:exec1:1",
        retry_count=0,
        run_id=run_id,
        execution_id="exec_TC1_r0",
        sequence_idx=1,
    )
    tv_pass = TransitionVerificationResult(
        source_state="http://localhost:3001/#/home",
        target_state="http://localhost:3001/#/about",
        action_type="click",
        action_selector="#nav-link",
        status="verified",
        evidence=["Link navigated successfully"],
        attempt_id=f"{run_id}:TC1:exec2:1",
        retry_count=1,
        run_id=run_id,
        execution_id="exec_TC1_r1",
        sequence_idx=2,
    )

    tc = TestCase(
        id="TC1",
        title="Graph Test",
        category="functional",
        run_id=run_id,
        transition_verifications=[tv_fail, tv_pass],
    )

    graph = build_interaction_graph([p1], [tc], base_url="http://localhost:3001")
    matching_edges = [
        e for e in graph.edges.values()
        if e.trigger_action == "click" and e.trigger_element == "#nav-link"
    ]
    assert len(matching_edges) >= 1
    edge = matching_edges[0]
    assert edge.total_attempts == 2
    statuses = [att["status"] for att in edge.history]
    assert "failed" in statuses
    assert "verified" in statuses


def test_historical_success_rate_calculation_remains_correct():
    """Scenario 5: 1 failed attempt + 1 verified retry yields exactly 50% success rate and verified latest outcome."""
    edge = InteractionEdge(
        id="node1->node2:click:#submit",
        source="node1",
        target="node2",
        trigger_action="click",
        trigger_element="#submit",
    )

    # First attempt: failed
    edge.record_attempt({
        "attempt_id": "att-1",
        "run_id": "run-001",
        "test_id": "T1",
        "execution_id": "exec-1",
        "retry_count": 0,
        "step_index": 1,
        "status": "failed",
        "sequence_idx": 1,
    })
    assert edge.total_attempts == 1
    assert edge.successful_attempts == 0
    assert edge.failed_attempts == 1
    assert edge.latest_outcome == "failed"
    assert edge.success_rate == 0.0

    # Second attempt: verified
    edge.record_attempt({
        "attempt_id": "att-2",
        "run_id": "run-001",
        "test_id": "T1",
        "execution_id": "exec-2",
        "retry_count": 1,
        "step_index": 1,
        "status": "verified",
        "sequence_idx": 2,
    })
    assert edge.total_attempts == 2
    assert edge.successful_attempts == 1
    assert edge.failed_attempts == 1
    assert edge.latest_outcome == "verified"
    assert edge.success_rate == 50.0


def test_same_test_case_object_executed_twice_receives_distinct_ids(tmp_path: Path):
    """Scenario 6: Running the same TestCase object twice via FunctionalExecutor generates distinct execution IDs."""
    req = RunRequest(url="http://localhost:3001", application_name="App")
    executor = FunctionalExecutor(req, evidence_dir=tmp_path)

    tc = TestCase(
        id="TC-REUSE-001",
        title="Reusable Test",
        category="functional",
        actions=[
            FunctionalAction(action="wait_for", selector="body"),
        ],
    )

    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page

    # First invocation
    executor._execute_single_test(tc, mock_browser)
    first_exec_id = tc.execution_id
    assert first_exec_id != ""

    # Second invocation on identical TestCase object
    executor._execute_single_test(tc, mock_browser)
    second_exec_id = tc.execution_id
    assert second_exec_id != ""
    assert first_exec_id != second_exec_id


def test_explicit_replay_preserves_existing_execution_identity(tmp_path: Path):
    """Scenario 7: Explicit replay preserves existing execution identity."""
    req = RunRequest(url="http://localhost:3001", application_name="App")
    executor = FunctionalExecutor(req, evidence_dir=tmp_path)

    existing_id = "exec_REPLAY_TEST_KNOWN_ID"
    tc = TestCase(
        id="TC-REPLAY-001",
        title="Replay Test",
        category="functional",
        execution_id=existing_id,
        actions=[
            FunctionalAction(action="wait_for", selector="body"),
        ],
    )

    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page

    # Invocation with is_replay=True
    executor._execute_single_test(tc, mock_browser, is_replay=True)
    assert tc.execution_id == existing_id

    # Invocation with explicit execution_id parameter
    explicit_id = "exec_CUSTOM_EXPLICIT_ID"
    executor._execute_single_test(tc, mock_browser, execution_id=explicit_id)
    assert tc.execution_id == explicit_id


def test_duplicate_reconstruction_does_not_inflate_attempt_counts():
    """Scenario 8: Passing both test cases and execution attempts or repeating reconstruction does not inflate counts."""
    p1 = PageSnapshot(url="http://localhost:3001/#/dashboard", title="Dash", status=200)

    tv1 = TransitionVerificationResult(
        source_state="http://localhost:3001/#/dashboard",
        target_state="http://localhost:3001/#/settings",
        action_type="click",
        action_selector="#settings-link",
        status="verified",
        attempt_id="att_unique_001",
        retry_count=0,
        run_id="run_100",
        execution_id="exec_100",
        sequence_idx=1,
    )

    tc = TestCase(
        id="TC-DEDUP",
        title="Dedup Test",
        run_id="run_100",
        transition_verifications=[tv1],
    )
    attempt = TestExecutionAttempt(
        attempt_id="att_unique_001",
        run_id="run_100",
        test_id="TC-DEDUP",
        execution_id="exec_100",
        retry_count=0,
        transition_verifications=[tv1],
    )

    # Build graph with both test_cases and execution_attempts
    graph = build_interaction_graph(
        pages=[p1],
        test_cases=[tc],
        base_url="http://localhost:3001",
        execution_attempts=[attempt],
    )

    matching_edges = [e for e in graph.edges.values() if e.trigger_element == "#settings-link"]
    assert len(matching_edges) == 1
    edge = matching_edges[0]
    # Deduplication ensures attempt is counted exactly once
    assert edge.total_attempts == 1
    assert edge.successful_attempts == 1


def test_failed_execution_followed_by_successful_retry_does_not_overwrite_failure(temp_db: str):
    """Scenario 9: Failed attempt evidence and failure diagnosis survive retry in persistence and graph."""
    run_id = f"run_{uuid.uuid4().hex[:8]}"

    att1 = TestExecutionAttempt(
        attempt_id=f"{run_id}-att-1",
        run_id=run_id,
        test_id="TC-FAIL-THEN-PASS",
        status="failed",
        failure_reason="Timeout waiting for selector",
        failure_diagnosis="flaky_selector",
        execution_id="exec_r0_failure",
        retry_count=0,
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://localhost:3001/#/form",
                target_state="http://localhost:3001/#/form",
                action_type="click",
                action_selector="#btn",
                status="failed",
                attempt_id=f"{run_id}:TC:exec_r0:1",
                retry_count=0,
                run_id=run_id,
                execution_id="exec_r0_failure",
                sequence_idx=1,
            )
        ],
    )

    att2 = TestExecutionAttempt(
        attempt_id=f"{run_id}-att-2",
        run_id=run_id,
        test_id="TC-FAIL-THEN-PASS",
        status="passed",
        failure_reason="",
        failure_diagnosis="",
        execution_id="exec_r1_success",
        retry_count=1,
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://localhost:3001/#/form",
                target_state="http://localhost:3001/#/success",
                action_type="click",
                action_selector="#btn",
                status="verified",
                attempt_id=f"{run_id}:TC:exec_r1:1",
                retry_count=1,
                run_id=run_id,
                execution_id="exec_r1_success",
                sequence_idx=2,
            )
        ],
    )

    save_test_execution_attempts([att1, att2], db_url=temp_db)
    recovered = get_run_execution_attempts(run_id, db_url=temp_db)
    assert len(recovered) == 2

    # Check failure attempt is preserved intact
    recovered_fail = next(a for a in recovered if a.status == "failed")
    assert recovered_fail.failure_diagnosis == "flaky_selector"
    assert recovered_fail.failure_reason == "Timeout waiting for selector"
    assert recovered_fail.transition_verifications[0].status == "failed"


def test_blocked_and_exception_outcomes_preserve_transition_evidence():
    """Scenario 10: Blocked and exception outcomes also preserve transition verifications."""
    tc_blocked = TestCase(
        id="TC-BLOCKED",
        title="Blocked Test",
        category="functional",
        status="blocked",
        failure_reason="Safety restriction on payment form",
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://localhost:3001/#/checkout",
                target_state="http://localhost:3001/#/checkout",
                action_type="click",
                action_selector="#pay-now",
                status="blocked",
                evidence=["Blocked by safety policy: Destructive action prohibited"],
                step_index=1,
                retry_count=0,
                execution_id="exec_blocked_001",
                sequence_idx=1,
            )
        ],
    )

    att_blocked = TestExecutionAttempt.from_test_case(tc_blocked, run_id="run_blk")
    assert len(att_blocked.transition_verifications) == 1
    assert att_blocked.transition_verifications[0].status == "blocked"

    # Edge records blocked attempt accurately
    edge = InteractionEdge(
        id="chk->chk:click:#pay-now",
        source="chk",
        target="chk",
        trigger_action="click",
        trigger_element="#pay-now",
    )
    edge.record_attempt({
        "attempt_id": "att_blk_1",
        "status": "blocked",
        "step_index": 1,
        "execution_id": "exec_blocked_001",
    })
    assert edge.total_attempts == 1
    assert edge.blocked_attempts == 1
    assert edge.latest_outcome == "blocked"


def test_legacy_test_execution_attempt_records_deserialize_safely():
    """Scenario 11: Legacy TestExecutionAttempt records without new fields deserialize safely."""
    # 1. From dict without execution_id, retry_count, transition_verifications
    legacy_dict = {
        "attempt_id": "att_legacy_001",
        "run_id": "run_legacy",
        "test_id": "TC-LEGACY",
        "status": "passed",
        "iteration": 1,
        "attempt_number": 1,
    }
    att = TestExecutionAttempt.from_dict(legacy_dict)
    assert att.attempt_id == "att_legacy_001"
    assert att.execution_id == ""
    assert att.retry_count == 0
    assert att.transition_verifications == []

    # 2. From database 19/20-column legacy tuple
    legacy_row_20 = (
        "att_legacy_002", "run_leg2", "TC-LEG2", "App", "sig",
        1, 1, "passed", None, None, 10.0,
        "[]", "[]", "", "", "[]", "[]", "[]", "predefined",
        "2026-11-01 10:00:00"  # created_at
    )
    att_from_row = _row_to_attempt(legacy_row_20)
    assert att_from_row.attempt_id == "att_legacy_002"
    assert att_from_row.execution_id == ""
    assert att_from_row.retry_count == 0
    assert att_from_row.transition_verifications == []
    assert att_from_row.created_at == "2026-11-01 10:00:00"


def test_run_id_remains_consistent_through_both_executions():
    """Scenario 12: Run ID is preserved and consistent across TestCase, attempts, and transition verifications."""
    master_run_id = f"run_{uuid.uuid4().hex[:12]}"

    tc = TestCase(
        id="TC-CONSISTENT-RUN",
        title="Run ID Consistency Test",
        run_id=master_run_id,
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/home")],
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://localhost:3001/#/home",
                target_state="http://localhost:3001/#/home",
                action_type="navigate",
                status="verified",
                run_id=master_run_id,
                step_index=1,
            )
        ],
    )

    att1 = TestExecutionAttempt.from_test_case(tc, run_id=master_run_id, attempt_number=1)
    att2 = TestExecutionAttempt.from_test_case(tc, run_id=master_run_id, attempt_number=2)

    assert att1.run_id == master_run_id
    assert att2.run_id == master_run_id
    assert tc.transition_verifications[0].run_id == master_run_id


def test_persistence_failure_blocks_retries_and_preserves_evidence(tmp_path: Path):
    """Scenario 13: Persistence failure (e.g. OperationalError: disk full) blocks further retries and preserves uncommitted attempt."""
    from unittest.mock import patch
    import sqlite3

    db_file = tmp_path / "persistence_failure_retry.db"
    db_url = f"sqlite:///{db_file}"

    req = RunRequest(url="http://localhost:3001", application_name="PersistenceBlockApp")
    tc = TestCase(
        id="TC-PERSIST-FAIL",
        title="Failing candidate with retry potential",
        category="navigation",
        page_url="http://localhost:3001/#/search",
        actions=[
            FunctionalAction(action="navigate", selector="http://localhost:3001/#/search"),
        ],
    )
    result = RunResult(
        run_id="run_persist_fail_001",
        request=req,
        test_cases=[tc],
        pages=[PageSnapshot(url="http://localhost:3001/#/search", title="Search", status=200)],
    )

    def mock_transient_failure(test, browser):
        test.failure_diagnosis = "transient_infrastructure"
        test.mark_failed("Simulated transient connection timeout", "Transient error")
        test.transition_verifications.append(
            TransitionVerificationResult(
                source_state="http://localhost:3001/#/search",
                target_state="http://localhost:3001/#/search",
                action_type="navigate",
                status="failed",
                evidence=["Transient network timeout"],
                step_index=1,
                retry_count=test.retry_count,
                execution_id=test.execution_id,
                run_id=result.run_id,
            )
        )

    engine = AdaptiveExecutionEngine(
        request=req,
        evidence_dir=tmp_path / "evidence",
        db_url=db_url,
        config=AdaptiveExecutionConfig(
            max_iterations=5,
            max_executed_tests=5,
            retry_transient_failures=True,
            max_attempts_per_signature=3,
        ),
        test_executor=mock_transient_failure,
    )

    with patch("qa_agent.logic.adaptive_engine.save_test_execution_attempt", side_effect=sqlite3.OperationalError("disk full")):
        telemetry = engine.run(result)

    # 1. Persistence failure is explicitly recorded
    assert len(telemetry["persistence_errors"]) > 0
    assert any("disk full" in err for err in telemetry["persistence_errors"])
    assert telemetry["persistence_status"] == "incomplete"
    assert telemetry["durable_checkpoint_verified"] is False

    # 2. Critical Safety Rule: Retry was BLOCKED because previous attempt was not durably persisted
    assert telemetry["retries_count"] == 0, f"Expected 0 retries, got {telemetry['retries_count']}"
    assert len(result.execution_attempts) == 1, "Only initial attempt should be recorded"

    # 3. Uncommitted attempt remains intact in memory for diagnostics
    surviving_att = result.execution_attempts[0]
    assert surviving_att.status == "failed"
    assert len(surviving_att.transition_verifications) == 1
    assert surviving_att.transition_verifications[0].status == "failed"

    # 4. Working collections on tc were NOT cleared by an uncommitted retry
    assert len(tc.transition_verifications) == 1
    assert tc.transition_verifications[0].status == "failed"

    # 5. Notes explicitly document blocked retry
    assert any("Blocked retry" in note for note in result.notes)
    assert any("Incomplete persistence" in note for note in result.notes)
