"""Durable tests for Phase 6.1: Evidence Model and Persistence.

Covers:
1. Save and retrieve a single attempt.
2. Preserve multiple attempts for the same test within one run.
3. Preserve attempts across multiple runs.
4. Retrieve attempts by run ID.
5. Retrieve historical attempts by application identity and stable test signature.
6. Prevent unrelated applications from sharing historical evidence.
7. Preserve failed evidence after a later passing attempt.
8. Preserve blocked and error statuses accurately.
9. Round-trip step results, assertions, errors, and evidence references.
10. Persist and retrieve prioritization history without changing score components.
11. Reinitialize the database without data loss.
12. Upgrade an existing database containing legacy records.
13. Handle empty and nullable fields safely.
14. Parameterized handling of identifiers and special characters.
15. Transaction atomicity and supported backend compatibility.
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from qa_agent.core.database import (
    DatabaseQueryError,
    _init,
    _open,
    delete_all_runs,
    delete_run,
    get_run_execution_attempts,
    get_run_prioritization_history,
    get_test_execution_history,
    sanitize_database_error,
    save_prioritization_scores,
    save_run,
    save_test_execution_attempt,
    save_test_execution_attempts,
)
from qa_agent.core.models import (
    AssertionResult,
    PageSnapshot,
    PrioritizationScore,
    RunRequest,
    RunResult,
    StepResult,
    TestCase,
    TestExecutionAttempt,
    compute_test_signature,
)


class TestAdaptiveEvidencePersistence(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "test_adaptive.sqlite")

    def tearDown(self):
        self.temp_dir.cleanup()

    # 1. Save and retrieve a single attempt
    def test_save_and_retrieve_single_attempt(self):
        attempt = TestExecutionAttempt(
            attempt_id="att-run1-tc01-1-1",
            run_id="run-001",
            test_id="FUNC-AUTH-001",
            application_name="TestApp",
            test_signature="auth::navigate:/login|fill:input#user:test",
            iteration=1,
            attempt_number=1,
            status="passed",
            started_at="2026-10-24T10:00:00Z",
            completed_at="2026-10-24T10:00:02Z",
            duration_ms=2000.0,
            step_results=[
                StepResult(
                    step_number=1,
                    description="Open login",
                    action="navigate",
                    expected_state="Login page visible",
                    actual_state="Login page visible",
                    status="passed",
                    duration_ms=1000.0,
                )
            ],
            assertion_results=[
                AssertionResult(
                    name="Login header check",
                    assertion_type="assert_visible",
                    expected="header",
                    actual="header",
                    passed=True,
                )
            ],
            failure_reason="",
            failure_diagnosis="",
            console_errors=[],
            network_errors=[],
            evidence_paths=["artifacts/run-001/evidence/step1.png"],
            provenance="predefined",
        )

        save_test_execution_attempt(attempt, self.db_path)
        retrieved = get_run_execution_attempts("run-001", self.db_path)

        self.assertEqual(len(retrieved), 1)
        res = retrieved[0]
        self.assertEqual(res.attempt_id, "att-run1-tc01-1-1")
        self.assertEqual(res.run_id, "run-001")
        self.assertEqual(res.test_id, "FUNC-AUTH-001")
        self.assertEqual(res.application_name, "TestApp")
        self.assertEqual(res.test_signature, "auth::navigate:/login|fill:input#user:test")
        self.assertEqual(res.iteration, 1)
        self.assertEqual(res.attempt_number, 1)
        self.assertEqual(res.status, "passed")
        self.assertEqual(res.duration_ms, 2000.0)
        self.assertEqual(len(res.step_results), 1)
        self.assertEqual(res.step_results[0].description, "Open login")
        self.assertEqual(len(res.assertion_results), 1)
        self.assertTrue(res.assertion_results[0].passed)
        self.assertEqual(res.evidence_paths, ["artifacts/run-001/evidence/step1.png"])

    # 2. Preserve multiple attempts for the same test within one run
    def test_preserve_multiple_attempts_same_test_within_run(self):
        attempt_1 = TestExecutionAttempt(
            attempt_id="att-run1-tc01-1-1",
            run_id="run-001",
            test_id="FUNC-AUTH-001",
            application_name="TestApp",
            test_signature="auth::login_flow",
            iteration=1,
            attempt_number=1,
            status="failed",
            failure_reason="Element not interactable",
            failure_diagnosis="Timing issue during form rendering",
            duration_ms=1500.0,
        )
        attempt_2 = TestExecutionAttempt(
            attempt_id="att-run1-tc01-2-1",
            run_id="run-001",
            test_id="FUNC-AUTH-001",
            application_name="TestApp",
            test_signature="auth::login_flow",
            iteration=2,
            attempt_number=1,
            status="passed",
            duration_ms=1800.0,
        )

        save_test_execution_attempts([attempt_1, attempt_2], self.db_path)
        retrieved = get_run_execution_attempts("run-001", self.db_path)

        self.assertEqual(len(retrieved), 2)
        # Verify attempt 1 was NOT overwritten and preserves failed state
        att1 = next(a for a in retrieved if a.attempt_id == "att-run1-tc01-1-1")
        self.assertEqual(att1.status, "failed")
        self.assertEqual(att1.failure_reason, "Element not interactable")
        self.assertEqual(att1.failure_diagnosis, "Timing issue during form rendering")
        self.assertEqual(att1.iteration, 1)

        # Verify attempt 2 is recorded alongside attempt 1
        att2 = next(a for a in retrieved if a.attempt_id == "att-run1-tc01-2-1")
        self.assertEqual(att2.status, "passed")
        self.assertEqual(att2.iteration, 2)

    # 3. Preserve attempts across multiple runs
    def test_preserve_attempts_across_multiple_runs(self):
        attempt_runA = TestExecutionAttempt(
            attempt_id="att-runA-tc01-1-1",
            run_id="run-A",
            test_id="FUNC-CART-001",
            application_name="StoreApp",
            test_signature="cart::add_item",
            iteration=1,
            status="passed",
        )
        attempt_runB = TestExecutionAttempt(
            attempt_id="att-runB-tc01-1-1",
            run_id="run-B",
            test_id="FUNC-CART-001",
            application_name="StoreApp",
            test_signature="cart::add_item",
            iteration=1,
            status="failed",
            failure_reason="Out of stock error",
        )

        save_test_execution_attempts([attempt_runA, attempt_runB], self.db_path)

        attempts_A = get_run_execution_attempts("run-A", self.db_path)
        attempts_B = get_run_execution_attempts("run-B", self.db_path)

        self.assertEqual(len(attempts_A), 1)
        self.assertEqual(attempts_A[0].status, "passed")

        self.assertEqual(len(attempts_B), 1)
        self.assertEqual(attempts_B[0].status, "failed")

    # 4. Retrieve attempts by run ID
    def test_retrieve_attempts_by_run_id(self):
        att1 = TestExecutionAttempt(attempt_id="att-1", run_id="target-run", test_id="T1")
        att2 = TestExecutionAttempt(attempt_id="att-2", run_id="target-run", test_id="T2")
        att3 = TestExecutionAttempt(attempt_id="att-3", run_id="other-run", test_id="T1")

        save_test_execution_attempts([att1, att2, att3], self.db_path)

        retrieved = get_run_execution_attempts("target-run", self.db_path)
        self.assertEqual(len(retrieved), 2)
        retrieved_ids = {a.attempt_id for a in retrieved}
        self.assertEqual(retrieved_ids, {"att-1", "att-2"})

    # 5. Retrieve historical attempts by application identity and stable test signature
    def test_retrieve_historical_attempts_by_app_and_signature(self):
        app = "JuiceShop"
        sig1 = "search::query:apple"
        sig2 = "search::query:banana"

        save_test_execution_attempts([
            TestExecutionAttempt(attempt_id="att-h1", run_id="run-1", test_id="T-01", application_name=app, test_signature=sig1, status="passed"),
            TestExecutionAttempt(attempt_id="att-h2", run_id="run-2", test_id="T-01", application_name=app, test_signature=sig1, status="failed", failure_reason="Search crashed"),
            TestExecutionAttempt(attempt_id="att-h3", run_id="run-2", test_id="T-02", application_name=app, test_signature=sig2, status="passed"),
        ], self.db_path)

        history_sig1 = get_test_execution_history(app, sig1, db_url=self.db_path)
        self.assertEqual(len(history_sig1), 2)
        history_statuses = {a.status for a in history_sig1}
        self.assertEqual(history_statuses, {"passed", "failed"})

        history_sig2 = get_test_execution_history(app, sig2, db_url=self.db_path)
        self.assertEqual(len(history_sig2), 1)
        self.assertEqual(history_sig2[0].attempt_id, "att-h3")

    # 6. Prevent unrelated applications from sharing historical evidence
    def test_prevent_unrelated_apps_sharing_evidence(self):
        sig = "common::auth_flow"
        save_test_execution_attempts([
            TestExecutionAttempt(attempt_id="app1-att", run_id="r1", test_id="T1", application_name="AppAlpha", test_signature=sig, status="failed", failure_reason="Alpha failed"),
            TestExecutionAttempt(attempt_id="app2-att", run_id="r2", test_id="T1", application_name="AppBeta", test_signature=sig, status="passed"),
        ], self.db_path)

        alpha_history = get_test_execution_history("AppAlpha", sig, db_url=self.db_path)
        self.assertEqual(len(alpha_history), 1)
        self.assertEqual(alpha_history[0].attempt_id, "app1-att")
        self.assertEqual(alpha_history[0].application_name, "AppAlpha")

        beta_history = get_test_execution_history("AppBeta", sig, db_url=self.db_path)
        self.assertEqual(len(beta_history), 1)
        self.assertEqual(beta_history[0].attempt_id, "app2-att")
        self.assertEqual(beta_history[0].application_name, "AppBeta")

        gamma_history = get_test_execution_history("AppGamma", sig, db_url=self.db_path)
        self.assertEqual(len(gamma_history), 0)

    # 7. Preserve failed evidence after a later passing attempt
    def test_preserve_failed_evidence_after_later_pass(self):
        att_failed = TestExecutionAttempt(
            attempt_id="att-fail-1",
            run_id="run-fail-pass",
            test_id="FUNC-PAY-CHECK",
            application_name="Shop",
            test_signature="cart::checkout_review",
            iteration=1,
            attempt_number=1,
            status="failed",
            failure_reason="Element not found: button#review",
            console_errors=["TypeError: Cannot read properties of undefined"],
            network_errors=["POST /api/cart 500 Internal Server Error"],
            evidence_paths=["artifacts/run/evidence/fail.png"],
        )
        att_passed = TestExecutionAttempt(
            attempt_id="att-pass-2",
            run_id="run-fail-pass",
            test_id="FUNC-PAY-CHECK",
            application_name="Shop",
            test_signature="cart::checkout_review",
            iteration=2,
            attempt_number=1,
            status="passed",
            console_errors=[],
            network_errors=[],
            evidence_paths=["artifacts/run/evidence/pass.png"],
        )

        save_test_execution_attempts([att_failed, att_passed], self.db_path)

        attempts = get_run_execution_attempts("run-fail-pass", self.db_path)
        self.assertEqual(len(attempts), 2)

        failed_retrieved = next(a for a in attempts if a.attempt_id == "att-fail-1")
        self.assertEqual(failed_retrieved.status, "failed")
        self.assertEqual(failed_retrieved.failure_reason, "Element not found: button#review")
        self.assertEqual(failed_retrieved.console_errors, ["TypeError: Cannot read properties of undefined"])
        self.assertEqual(failed_retrieved.network_errors, ["POST /api/cart 500 Internal Server Error"])
        self.assertEqual(failed_retrieved.evidence_paths, ["artifacts/run/evidence/fail.png"])

    # 8. Preserve blocked and error statuses accurately
    def test_preserve_blocked_and_error_statuses_accurately(self):
        att_blocked = TestExecutionAttempt(
            attempt_id="att-blk",
            run_id="run-statuses",
            test_id="FUNC-CHECKOUT-001",
            application_name="Shop",
            status="blocked",
            failure_reason="Requires authentication and allow_mutations=True",
        )
        att_error = TestExecutionAttempt(
            attempt_id="att-err",
            run_id="run-statuses",
            test_id="FUNC-INFRA-001",
            application_name="Shop",
            status="error",
            failure_reason="Playwright browser process disconnected unexpectedly",
        )

        save_test_execution_attempts([att_blocked, att_error], self.db_path)
        attempts = get_run_execution_attempts("run-statuses", self.db_path)

        blk = next(a for a in attempts if a.attempt_id == "att-blk")
        self.assertEqual(blk.status, "blocked")
        self.assertIn("Requires authentication", blk.failure_reason)

        err = next(a for a in attempts if a.attempt_id == "att-err")
        self.assertEqual(err.status, "error")
        self.assertIn("disconnected", err.failure_reason)

    # 9. Round-trip step results, assertions, errors, and evidence references
    def test_round_trip_step_results_assertions_errors_evidence(self):
        step1 = StepResult(
            step_number=1,
            description="Type email",
            action="fill",
            expected_state="Email input filled",
            actual_state="Email input filled",
            status="passed",
            duration_ms=120.0,
            evidence_path="evidence/step1.png",
        )
        step2 = StepResult(
            step_number=2,
            description="Click submit",
            action="click",
            expected_state="Form sent",
            actual_state="Button disabled",
            status="failed",
            duration_ms=450.0,
            evidence_path="evidence/step2_fail.png",
        )
        ar1 = AssertionResult(
            name="URL assertion",
            assertion_type="assert_url",
            expected="https://app.test/done",
            actual="https://app.test/form",
            passed=False,
            message="Navigation did not occur",
        )

        attempt = TestExecutionAttempt(
            attempt_id="att-rt-01",
            run_id="run-rt",
            test_id="T-RT",
            application_name="ComplexApp",
            test_signature="form::submit",
            iteration=1,
            attempt_number=1,
            status="failed",
            started_at="2026-10-24T12:00:00Z",
            completed_at="2026-10-24T12:00:01Z",
            duration_ms=570.0,
            step_results=[step1, step2],
            assertion_results=[ar1],
            failure_reason="Form submission failed",
            failure_diagnosis="Validation error triggered on submit",
            console_errors=["Console error 1", "Console error 2"],
            network_errors=["502 Bad Gateway"],
            evidence_paths=["evidence/step1.png", "evidence/step2_fail.png"],
            provenance="ai_generated",
        )

        save_test_execution_attempt(attempt, self.db_path)
        retrieved = get_run_execution_attempts("run-rt", self.db_path)[0]

        # Assert StepResults round-trip
        self.assertEqual(len(retrieved.step_results), 2)
        self.assertEqual(retrieved.step_results[0].step_number, 1)
        self.assertEqual(retrieved.step_results[0].status, "passed")
        self.assertEqual(retrieved.step_results[1].step_number, 2)
        self.assertEqual(retrieved.step_results[1].status, "failed")
        self.assertEqual(retrieved.step_results[1].evidence_path, "evidence/step2_fail.png")

        # Assert AssertionResults round-trip
        self.assertEqual(len(retrieved.assertion_results), 1)
        self.assertEqual(retrieved.assertion_results[0].name, "URL assertion")
        self.assertFalse(retrieved.assertion_results[0].passed)
        self.assertEqual(retrieved.assertion_results[0].message, "Navigation did not occur")

        # Assert Errors & Evidence round-trip
        self.assertEqual(retrieved.console_errors, ["Console error 1", "Console error 2"])
        self.assertEqual(retrieved.network_errors, ["502 Bad Gateway"])
        self.assertEqual(retrieved.evidence_paths, ["evidence/step1.png", "evidence/step2_fail.png"])
        self.assertEqual(retrieved.provenance, "ai_generated")

    # 10. Persist and retrieve prioritization history without changing its score components
    def test_persist_and_retrieve_prioritization_history(self):
        prio1 = PrioritizationScore(
            id="prio-001",
            test_id="FUNC-SEARCH-001",
            run_id="run-prio",
            test_signature="search::query:apple",
            iteration=1,
            total_score=87.25,
            risk_score=35.0,
            novelty_score=20.0,
            uncertainty_score=15.0,
            expected_coverage_gain=25.0,
            execution_cost_penalty=7.75,
            prerequisite_satisfaction=1.0,
            explanation="Critical search route uncovered; low execution duration.",
        )
        prio2 = PrioritizationScore(
            id="prio-002",
            test_id="FUNC-AUTH-002",
            run_id="run-prio",
            test_signature="auth::invalid_login",
            iteration=1,
            total_score=64.5,
            risk_score=25.0,
            novelty_score=10.0,
            uncertainty_score=20.0,
            expected_coverage_gain=15.0,
            execution_cost_penalty=5.5,
            prerequisite_satisfaction=1.0,
            explanation="Authentication validation with past failures.",
        )

        save_prioritization_scores([prio1, prio2], self.db_path)
        retrieved = get_run_prioritization_history("run-prio", self.db_path)

        self.assertEqual(len(retrieved), 2)
        # Order should be total_score DESC
        self.assertEqual(retrieved[0].id, "prio-001")
        self.assertEqual(retrieved[0].total_score, 87.25)
        self.assertEqual(retrieved[0].risk_score, 35.0)
        self.assertEqual(retrieved[0].novelty_score, 20.0)
        self.assertEqual(retrieved[0].uncertainty_score, 15.0)
        self.assertEqual(retrieved[0].expected_coverage_gain, 25.0)
        self.assertEqual(retrieved[0].execution_cost_penalty, 7.75)
        self.assertEqual(retrieved[0].prerequisite_satisfaction, 1.0)
        self.assertEqual(retrieved[0].explanation, "Critical search route uncovered; low execution duration.")

        self.assertEqual(retrieved[1].id, "prio-002")
        self.assertEqual(retrieved[1].total_score, 64.5)

    # 11. Reinitialize the database without data loss
    def test_reinitialize_database_without_data_loss(self):
        conn, ph = _open(self.db_path)
        _init(conn, ph)

        attempt = TestExecutionAttempt(attempt_id="att-init-1", run_id="run-init", test_id="T1", status="passed")
        save_test_execution_attempt(attempt, self.db_path)

        prio = PrioritizationScore(id="p-init-1", test_id="T1", run_id="run-init", total_score=50.0)
        save_prioritization_scores([prio], self.db_path)

        # Call _init multiple times
        _init(conn, ph)
        _init(conn, ph)
        conn.close()

        # Verify data is still intact
        attempts = get_run_execution_attempts("run-init", self.db_path)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0].attempt_id, "att-init-1")

        prios = get_run_prioritization_history("run-init", self.db_path)
        self.assertEqual(len(prios), 1)
        self.assertEqual(prios[0].id, "p-init-1")

    # 12. Upgrade an existing database containing legacy records
    def test_upgrade_existing_database_containing_legacy_records(self):
        # Manually create legacy schema without attempt/prioritization tables
        raw_conn = sqlite3.connect(self.db_path)
        c = raw_conn.cursor()
        c.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY, application_name TEXT, status TEXT)")
        c.execute("INSERT INTO runs (run_id, application_name, status) VALUES ('legacy-run', 'LegacyApp', 'completed')")
        c.execute("CREATE TABLE test_cases (run_id TEXT, id TEXT, title TEXT, PRIMARY KEY (run_id, id))")
        c.execute("INSERT INTO test_cases (run_id, id, title) VALUES ('legacy-run', 'TC-OLD', 'Old test')")
        raw_conn.commit()
        raw_conn.close()

        # Run _init on this legacy database
        conn, ph = _open(self.db_path)
        _init(conn, ph)
        conn.close()

        # Verify legacy data preserved
        raw_conn = sqlite3.connect(self.db_path)
        c = raw_conn.cursor()
        c.execute("SELECT run_id, application_name FROM runs WHERE run_id='legacy-run'")
        self.assertEqual(c.fetchone(), ("legacy-run", "LegacyApp"))
        c.execute("SELECT id, title FROM test_cases WHERE id='TC-OLD'")
        self.assertEqual(c.fetchone(), ("TC-OLD", "Old test"))

        # Verify new tables are usable
        attempt = TestExecutionAttempt(attempt_id="att-upg-1", run_id="legacy-run", test_id="TC-OLD", application_name="LegacyApp", status="passed")
        save_test_execution_attempt(attempt, self.db_path)
        retrieved = get_run_execution_attempts("legacy-run", self.db_path)
        self.assertEqual(len(retrieved), 1)
        raw_conn.close()

    # 13. Handle empty and nullable fields safely
    def test_handle_empty_and_nullable_fields_safely(self):
        attempt = TestExecutionAttempt(
            attempt_id="att-empty",
            run_id="run-empty",
            test_id="T-EMPTY",
            application_name="",
            test_signature="",
            iteration=1,
            attempt_number=1,
            status="passed",
            started_at=None,
            completed_at=None,
            duration_ms=0.0,
            step_results=[],
            assertion_results=[],
            failure_reason="",
            failure_diagnosis="",
            console_errors=[],
            network_errors=[],
            evidence_paths=[],
            provenance="predefined",
            created_at=None,
        )
        save_test_execution_attempt(attempt, self.db_path)
        res = get_run_execution_attempts("run-empty", self.db_path)[0]

        self.assertEqual(res.attempt_id, "att-empty")
        self.assertIsNone(res.started_at)
        self.assertIsNone(res.completed_at)
        self.assertEqual(res.step_results, [])
        self.assertEqual(res.assertion_results, [])
        self.assertEqual(res.console_errors, [])
        self.assertEqual(res.network_errors, [])
        self.assertEqual(res.evidence_paths, [])

    # 14. Parameterized handling of identifiers and values
    def test_parameterized_handling_of_identifiers_and_values(self):
        tricky_id = "run'; DROP TABLE test_execution_attempts; --"
        tricky_app = "App \"Quote\" & 'SingleQuote' -- injection"
        tricky_expl = "Score: 100% / <script>alert('xss')</script> \n newline \t tab"

        attempt = TestExecutionAttempt(
            attempt_id=f"att-{tricky_id}",
            run_id=tricky_id,
            test_id="T-INJECT",
            application_name=tricky_app,
            test_signature="sig::inject",
            failure_reason="Failed with 'quoted' text and -- comment",
        )
        save_test_execution_attempt(attempt, self.db_path)

        prio = PrioritizationScore(
            id=f"prio-{tricky_id}",
            test_id="T-INJECT",
            run_id=tricky_id,
            explanation=tricky_expl,
        )
        save_prioritization_scores([prio], self.db_path)

        # Retrieve safely
        attempts = get_run_execution_attempts(tricky_id, self.db_path)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0].application_name, tricky_app)
        self.assertIn("'quoted'", attempts[0].failure_reason)

        prios = get_run_prioritization_history(tricky_id, self.db_path)
        self.assertEqual(len(prios), 1)
        self.assertEqual(prios[0].explanation, tricky_expl)

    # 15. Transaction atomicity on delete and cascade cleanup
    def test_delete_run_cascades_attempts_and_prioritization(self):
        run_id = "run-cascade-del"
        attempt = TestExecutionAttempt(attempt_id="att-del-1", run_id=run_id, test_id="T1")
        prio = PrioritizationScore(id="prio-del-1", test_id="T1", run_id=run_id)

        save_test_execution_attempt(attempt, self.db_path)
        save_prioritization_scores([prio], self.db_path)

        self.assertEqual(len(get_run_execution_attempts(run_id, self.db_path)), 1)
        self.assertEqual(len(get_run_prioritization_history(run_id, self.db_path)), 1)

        delete_run(run_id, self.db_path)

        self.assertEqual(len(get_run_execution_attempts(run_id, self.db_path)), 0)
        self.assertEqual(len(get_run_prioritization_history(run_id, self.db_path)), 0)

    # 16. Test from_test_case factory helper
    def test_from_test_case_factory_preserves_execution_details(self):
        tc = TestCase(
            id="FUNC-FLOW-001",
            title="Cart flow",
            category="cart",
            status="passed",
            duration_ms=450.0,
            start_time="2026-10-24T12:00:00Z",
            step_results=[
                StepResult(step_number=1, description="Navigate", action="navigate", expected_state="", actual_state="", status="passed")
            ],
            assertion_results=[
                AssertionResult(name="Cart badge", assertion_type="assert_text", expected="1", actual="1", passed=True)
            ],
            provenance="heuristic",
        )

        attempt = TestExecutionAttempt.from_test_case(
            tc,
            run_id="run-factory",
            application_name="ShopApp",
            iteration=1,
            attempt_number=1,
        )

        self.assertEqual(attempt.test_id, "FUNC-FLOW-001")
        self.assertEqual(attempt.application_name, "ShopApp")
        self.assertEqual(attempt.status, "passed")
        self.assertEqual(attempt.duration_ms, 450.0)
        self.assertEqual(len(attempt.step_results), 1)
        self.assertEqual(len(attempt.assertion_results), 1)
        self.assertEqual(attempt.provenance, "heuristic")
        self.assertTrue(attempt.test_signature.startswith("cart::"))

    # -----------------------------------------------------------------------
    # Finding 3: Historical Database Error Visibility Tests
    # -----------------------------------------------------------------------
    def test_finding3_valid_query_with_no_matching_history_returns_empty_list(self):
        # Successful query against initialized DB with no matching attempts returns []
        history = get_test_execution_history("MyApp", "non-existent-signature", db_url=self.db_path)
        self.assertEqual(history, [])

    def test_finding3_valid_query_with_historical_attempts_returns_attempts(self):
        att = TestExecutionAttempt(
            attempt_id="att-f3-1",
            run_id="run-f3",
            test_id="t-f3",
            application_name="AppF3",
            test_signature="sig-f3-valid",
            status="passed",
        )
        save_test_execution_attempt(att, self.db_path)
        history = get_test_execution_history("AppF3", "sig-f3-valid", db_url=self.db_path)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].attempt_id, "att-f3-1")

    def test_finding3_unavailable_or_invalid_database_raises_database_query_error(self):
        # Querying an invalid or corrupted database path must raise DatabaseQueryError, not return []
        invalid_path = str(Path(self.temp_dir.name) / "non_existent_dir" / "bad" / "invalid.db")
        with self.assertRaises(DatabaseQueryError) as ctx:
            get_test_execution_history("MyApp", "sig-any", db_url=invalid_path)
        self.assertIn("Database", str(ctx.exception))

    def test_finding3_sanitized_database_error_redacts_credentials_and_secrets(self):
        raw_error = "postgresql://user_admin:SuperSecretPass999@localhost:5432/qadb: connection refused"
        sanitized = sanitize_database_error(raw_error)
        self.assertNotIn("SuperSecretPass999", sanitized)
        self.assertIn("postgresql://[REDACTED]@", sanitized)

    def test_finding3_caller_adaptive_engine_handles_db_failure_and_records_persistence_error(self):
        from qa_agent.logic.adaptive_engine import AdaptiveExecutionEngine
        from qa_agent.core.models import FunctionalAction

        tc = TestCase(
            id="FUNC-TEST-DB-ERR",
            title="Search test",
            category="search",
            actions=[FunctionalAction(action="navigate", selector="http://127.0.0.1:3000/#/search")],
        )
        req = RunRequest(url="http://127.0.0.1:3000", application_name="AppDbErr")
        res = RunResult(
            request=req,
            run_id="run-db-err",
            test_cases=[tc],
            pages=[PageSnapshot(url="http://127.0.0.1:3000", title="Home", status=200)],
        )

        # Point engine to an invalid db_url that cannot connect
        bad_db_path = str(Path(self.temp_dir.name) / "no_such_folder" / "missing" / "db.sqlite")
        engine = AdaptiveExecutionEngine(
            request=req,
            evidence_dir=Path(self.temp_dir.name) / "evidence",
            db_url=bad_db_path,
            test_executor=lambda t, b: t.mark_passed("OK"),
        )
        telemetry = engine.run(res)

        # Engine should NOT crash; it should record the persistence error and continue with reduced historical knowledge
        self.assertGreater(len(telemetry["persistence_errors"]), 0)
        self.assertTrue(any("Historical query failed" in pe for pe in telemetry["persistence_errors"]))
        self.assertTrue(any("Historical database query warning" in note for note in res.notes))


if __name__ == "__main__":
    unittest.main()
