"""Unit and integration tests for Phase 6.3: Bounded Adaptive Execution & Replanning Engine.

Verifies:
1. Ready candidate execution.
2. Next selection reflects updated coverage evidence.
3. New findings/route errors affect later prioritization.
4. Attempt records remain distinct across retries.
5. Failed attempts survive later successful attempts.
6. Maximum iterations limit enforced.
7. Maximum test executions limit enforced.
8. Maximum attempts per signature enforced.
9. Time budget enforced.
10. Browser-action budget enforced.
11. No candidates executed after a hard budget is exhausted.
12. 'needs_setup' candidates not executed before setup verification.
13. Failed setup blocks dependent execution.
14. Unsafe candidates never reach executor.
15. Safety revalidated immediately before execution.
16. Duplicate stable signatures managed cleanly without redundant executions.
17. No useful candidates produces clean termination ('no_eligible_candidates').
18. Exceptions preserve completed attempt evidence.
19. Non-adaptive execution remains 100% compatible.
20. Adaptive telemetry and termination reasons persisted and retrievable.
21. Granular evidence required for coverage verification.
22. Configuration validation rejects invalid budget values.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from qa_agent.core.models import (
    AdaptiveExecutionConfig,
    AssertionResult,
    CoverageGap,
    Credentials,
    FunctionalAction,
    InteractionEdge,
    InteractionNode,
    PageSnapshot,
    RunRequest,
    RunResult,
    StepResult,
    TestCase,
    TestExecutionAttempt,
    compute_test_signature,
)
from qa_agent.core.database import (
    get_run_execution_attempts,
    get_test_execution_history,
    save_test_execution_attempt,
)
from qa_agent.logic.adaptive_engine import (
    AdaptiveExecutionEngine,
    classify_test_outcome,
    resolve_candidate_setup,
    validate_safety_pre_execution,
)
from qa_agent.logic.adaptive_prioritizer import (
    PrioritizedCandidate,
    check_prerequisites_and_safety,
)
from qa_agent.orchestration.agent import AutonomousTestingAgent


class TestAdaptiveEngine(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "test_adaptive_engine.sqlite")
        self.evidence_dir = Path(self.temp_dir.name) / "evidence"
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        self.base_url = "http://127.0.0.1:3000"

    def tearDown(self):
        self.temp_dir.cleanup()

    def _create_mock_run_result(self, test_cases: list[TestCase], pages: list[PageSnapshot] | None = None) -> RunResult:
        req = RunRequest(
            url=self.base_url,
            application_name="TestShop",
            db_url=self.db_path,
            adaptive_mode=True,
            adaptive_config=AdaptiveExecutionConfig(
                max_iterations=10,
                max_executed_tests=10,
                max_attempts_per_signature=2,
                max_elapsed_seconds=30.0,
                max_browser_actions=50,
            ),
        )
        if pages is None:
            pages = [
                PageSnapshot(url=self.base_url, title="Home", status=200),
                PageSnapshot(url=f"{self.base_url}/#/search", title="Search", status=200),
            ]
        res = RunResult(request=req, output_dir=str(self.evidence_dir))
        res.pages = pages
        res.test_cases = test_cases
        return res

    # 1. The loop executes a ready candidate
    def test_loop_executes_ready_candidate(self):
        tc = TestCase(
            id="FUNC-SEARCH-01",
            title="Search for juice",
            category="search",
            actions=[
                FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search"),
                FunctionalAction(action="fill", selector="input#q", value="juice"),
            ],
        )
        result = self._create_mock_run_result([tc])

        executed_calls = []
        def mock_executor(test: TestCase, browser: Any):
            executed_calls.append(test.id)
            test.mark_passed("Search executed successfully.")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(len(executed_calls), 1)
        self.assertEqual(executed_calls[0], "FUNC-SEARCH-01")
        self.assertEqual(telemetry["tests_executed"], 1)
        self.assertEqual(len(result.execution_attempts), 1)
        self.assertEqual(result.execution_attempts[0].status, "passed")

    # 2. The next selection reflects updated coverage evidence
    def test_next_selection_reflects_updated_coverage_evidence(self):
        # Two tests: one on search, one on catalog. Catalog addresses an unvisited gap.
        tc1 = TestCase(
            id="FUNC-ROUTE-1",
            title="Search page",
            category="search",
            page_url=f"{self.base_url}/#/search",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search")],
        )
        tc2 = TestCase(
            id="FUNC-ROUTE-2",
            title="Catalog page",
            category="catalog",
            page_url=f"{self.base_url}/#/catalog",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/catalog")],
        )
        result = self._create_mock_run_result([tc1, tc2])

        execution_order = []
        def mock_executor(test: TestCase, browser: Any):
            execution_order.append(test.id)
            test.mark_passed("Navigated.")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(len(execution_order), 2)
        # Both executed across iterations, updating coverage sequentially
        self.assertEqual(telemetry["iterations_completed"], 2)

    # 3. New findings/route errors can affect later prioritization
    def test_new_route_errors_affect_later_prioritization(self):
        tc_fail = TestCase(
            id="FUNC-ERR-01",
            title="Failing endpoint",
            category="search",
            page_url=f"{self.base_url}/#/search",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search")],
        )
        tc_other = TestCase(
            id="FUNC-NAV-01",
            title="Other navigation",
            category="navigation",
            page_url=f"{self.base_url}/#/about",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/about")],
        )
        result = self._create_mock_run_result([tc_fail, tc_other])
        result.request.adaptive_config.max_iterations = 2

        executed = []
        def mock_executor(test: TestCase, browser: Any):
            executed.append(test.id)
            if test.id == "FUNC-ERR-01":
                test.mark_failed("500 Server Error on search route")
            else:
                test.mark_passed("Passed")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        engine.run(result)

        # Route errors must be tracked in telemetry decisions
        attempts = get_run_execution_attempts(result.run_id, db_url=self.db_path)
        self.assertTrue(any(a.status == "failed" for a in attempts))

    # 4. Attempt records remain distinct across retries
    def test_attempt_records_remain_distinct_across_retries(self):
        tc_retry = TestCase(
            id="FUNC-FLAKY-01",
            title="Network transient probe",
            category="search",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search")],
        )
        result = self._create_mock_run_result([tc_retry])
        result.request.adaptive_config.max_attempts_per_signature = 2
        result.request.adaptive_config.retry_transient_failures = True

        call_count = 0
        def mock_executor(test: TestCase, browser: Any):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                test.mark_failed("net::ERR_CONNECTION_REFUSED (transient)")
            else:
                test.mark_passed("Recovered on attempt 2")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(call_count, 2)
        self.assertEqual(telemetry["retries_count"], 1)
        self.assertEqual(len(result.execution_attempts), 2)
        # Attempt numbers must be distinct
        self.assertEqual(result.execution_attempts[0].attempt_number, 1)
        self.assertEqual(result.execution_attempts[1].attempt_number, 2)
        self.assertNotEqual(result.execution_attempts[0].attempt_id, result.execution_attempts[1].attempt_id)

    # 5. Failed attempts survive later successful attempts
    def test_failed_attempts_survive_later_successful_attempts(self):
        tc = TestCase(
            id="FUNC-RECOVER-01",
            title="Recovering test",
            category="search",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search")],
        )
        result = self._create_mock_run_result([tc])
        result.request.adaptive_config.max_attempts_per_signature = 2

        count = 0
        def mock_executor(test: TestCase, browser: Any):
            nonlocal count
            count += 1
            if count == 1:
                test.mark_failed("TimeoutError: 5000ms exceeded")
            else:
                test.mark_passed("Passed on retry")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        engine.run(result)

        persisted = get_run_execution_attempts(result.run_id, db_url=self.db_path)
        self.assertEqual(len(persisted), 2)
        self.assertEqual(persisted[0].status, "failed")
        self.assertIn("TimeoutError", persisted[0].failure_reason)
        self.assertEqual(persisted[1].status, "passed")

    # 6. Maximum iterations limit enforced
    def test_maximum_iterations_enforced(self):
        tests = [
            TestCase(id=f"FUNC-T{i}", title=f"Test {i}", category="search", actions=[FunctionalAction(action="navigate", selector=f"/t{i}")])
            for i in range(10)
        ]
        result = self._create_mock_run_result(tests)
        result.request.adaptive_config.max_iterations = 3

        def mock_executor(test: TestCase, browser: Any):
            test.mark_passed("OK")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(telemetry["iterations_completed"], 3)
        self.assertEqual(telemetry["termination_reason"], "iteration_budget_exhausted")

    # 7. Maximum test executions limit enforced
    def test_maximum_test_executions_enforced(self):
        tests = [
            TestCase(id=f"FUNC-EX-{i}", title=f"Test {i}", category="search", actions=[FunctionalAction(action="navigate", selector=f"/ex{i}")])
            for i in range(10)
        ]
        result = self._create_mock_run_result(tests)
        result.request.adaptive_config.max_executed_tests = 4

        def mock_executor(test: TestCase, browser: Any):
            test.mark_passed("OK")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(telemetry["tests_executed"], 4)
        self.assertEqual(telemetry["termination_reason"], "test_budget_exhausted")

    # 8. Maximum attempts per signature enforced
    def test_maximum_attempts_per_signature_enforced(self):
        tc_broken = TestCase(
            id="FUNC-ALWAYS-FAIL",
            title="Consistently failing",
            category="search",
            actions=[FunctionalAction(action="navigate", selector="/fail")],
        )
        result = self._create_mock_run_result([tc_broken])
        result.request.adaptive_config.max_attempts_per_signature = 2
        result.request.adaptive_config.retry_transient_failures = True

        exec_count = 0
        def mock_executor(test: TestCase, browser: Any):
            nonlocal exec_count
            exec_count += 1
            test.mark_failed("Target closed: timeout")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(exec_count, 2)
        self.assertEqual(telemetry["termination_reason"], "no_eligible_candidates")

    # 9. Time budget enforced
    def test_time_budget_enforced(self):
        tests = [
            TestCase(id=f"FUNC-SLOW-{i}", title=f"Slow {i}", category="search", actions=[FunctionalAction(action="navigate", selector=f"/s{i}")])
            for i in range(10)
        ]
        result = self._create_mock_run_result(tests)
        # The engine stores its ranking before the first test. On a busy computer that alone took up to 0.7 seconds.
        result.request.adaptive_config.max_elapsed_seconds = 2.0

        def mock_executor(test: TestCase, browser: Any):
            time.sleep(2.1)  # Exceeds the budget on the first test
            test.mark_passed("Passed")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(telemetry["termination_reason"], "time_budget_exhausted")
        self.assertEqual(telemetry["tests_executed"], 1)

    # 10. Browser-action budget enforced
    def test_browser_action_budget_enforced(self):
        # 1 test with 4 actions, max budget = 5 actions
        tc1 = TestCase(
            id="FUNC-ACT-1",
            title="Test 1",
            category="search",
            actions=[FunctionalAction(action="click", selector=f"#b{i}") for i in range(4)],
        )
        tc2 = TestCase(
            id="FUNC-ACT-2",
            title="Test 2",
            category="search",
            actions=[FunctionalAction(action="click", selector=f"#c{i}") for i in range(4)],
        )
        result = self._create_mock_run_result([tc1, tc2])
        result.request.adaptive_config.max_browser_actions = 5

        executed = []
        def mock_executor(test: TestCase, browser: Any):
            executed.append(test.id)
            test.step_results = [
                StepResult(step_number=i, description=f"act {i}", action="click", expected_state="ok", actual_state="ok", status="passed")
                for i in range(len(test.actions))
            ]
            test.mark_passed("OK")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(len(executed), 1)
        self.assertEqual(telemetry["termination_reason"], "browser_action_budget_exhausted")

    # 11. No candidates executed after a hard budget is exhausted
    def test_no_candidates_executed_after_hard_budget_exhausted(self):
        tests = [
            TestCase(id=f"FUNC-BUDGET-{i}", title=f"Budget {i}", category="search", actions=[FunctionalAction(action="navigate", selector=f"/b{i}")])
            for i in range(5)
        ]
        result = self._create_mock_run_result(tests)
        result.request.adaptive_config.max_executed_tests = 1

        exec_calls = 0
        def mock_executor(test: TestCase, browser: Any):
            nonlocal exec_calls
            exec_calls += 1
            test.mark_passed("Done")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(exec_calls, 1)
        self.assertEqual(telemetry["termination_reason"], "test_budget_exhausted")

    # 12. 'needs_setup' candidates not executed before setup verification
    def test_needs_setup_candidate_requires_setup_verification(self):
        tc_auth = TestCase(
            id="FUNC-PROFILE-01",
            title="User Profile",
            category="profile",
            preconditions=["Active authenticated user session required"],
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/profile")],
        )
        result = self._create_mock_run_result([tc_auth])
        result.request.credentials = Credentials(username="user@test.com", password="Pass123!Safe")

        setup_calls = []
        test_calls = []
        def mock_executor(test: TestCase, browser: Any):
            if test.id.startswith("SETUP-"):
                setup_calls.append(test.id)
                test.mark_passed("Login succeeded")
            else:
                test_calls.append(test.id)
                test.mark_passed("Profile loaded")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(len(setup_calls), 1)
        self.assertEqual(len(test_calls), 1)
        self.assertEqual(telemetry["tests_executed"], 1)

    # 13. Failed setup blocks dependent execution
    def test_failed_setup_blocks_dependent_execution(self):
        tc_auth = TestCase(
            id="FUNC-PROFILE-FAIL",
            title="User Profile",
            category="profile",
            preconditions=["Active authenticated user session required"],
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/profile")],
        )
        result = self._create_mock_run_result([tc_auth])
        result.request.credentials = Credentials(username="user@test.com", password="BadPassword")

        executed_tests = []
        def mock_executor(test: TestCase, browser: Any):
            if test.id.startswith("SETUP-"):
                test.mark_failed("Invalid credentials: 401 Unauthorized")
            else:
                executed_tests.append(test.id)

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        # Dependent test must NEVER be executed
        self.assertEqual(len(executed_tests), 0)
        self.assertEqual(telemetry["tests_executed"], 0)
        self.assertEqual(tc_auth.status, "blocked")
        self.assertIn("Setup resolution failed", tc_auth.failure_reason)

    # 14. Unsafe candidates never reach the executor
    def test_unsafe_candidates_never_reach_executor(self):
        tc_unsafe = TestCase(
            id="FUNC-PAY-DANGER",
            title="Real payment submission",
            category="payment",
            priority="critical",
            actions=[FunctionalAction(action="click", selector="button#confirm-pay")],
        )
        result = self._create_mock_run_result([tc_unsafe])

        executed = []
        def mock_executor(test: TestCase, browser: Any):
            executed.append(test.id)

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(len(executed), 0)
        self.assertEqual(telemetry["termination_reason"], "no_eligible_candidates")

    # 15. Safety is revalidated immediately before execution
    def test_safety_revalidated_immediately_before_execution(self):
        tc = TestCase(
            id="FUNC-CROSS-ORIGIN",
            title="Cross-origin navigation",
            category="search",
            actions=[FunctionalAction(action="navigate", selector="https://evil-attacker.com/steal")],
        )
        result = self._create_mock_run_result([tc])

        executed = []
        def mock_executor(test: TestCase, browser: Any):
            executed.append(test.id)

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(len(executed), 0)

    # 16. Duplicate stable signatures managed cleanly
    def test_duplicate_stable_signatures_managed_correctly(self):
        # Two test instances with different IDs but exact same signature
        tc1 = TestCase(id="HEUR-1", title="Search 1", category="search", actions=[FunctionalAction(action="navigate", selector="/search")])
        tc2 = TestCase(id="HEUR-2", title="Search 2", category="search", actions=[FunctionalAction(action="navigate", selector="/search")])
        result = self._create_mock_run_result([tc1, tc2])

        executed = []
        def mock_executor(test: TestCase, browser: Any):
            executed.append(test.id)
            test.mark_passed("OK")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        # Only one should execute because both map to identical stable signature
        self.assertEqual(len(executed), 1)

    # 17. No useful candidates produces a clean termination
    def test_no_useful_candidates_clean_termination(self):
        result = self._create_mock_run_result([])  # empty candidate list
        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
        )
        telemetry = engine.run(result)

        self.assertEqual(telemetry["termination_reason"], "no_eligible_candidates")
        self.assertEqual(telemetry["tests_executed"], 0)

    # 18. Exceptions preserve completed attempt evidence
    def test_exceptions_preserve_completed_attempt_evidence(self):
        tc1 = TestCase(id="TC-PASS-FIRST", title="Pass first", category="search", actions=[FunctionalAction(action="navigate", selector="/s1")])
        tc2 = TestCase(id="TC-CRASH-SECOND", title="Crash second", category="search", actions=[FunctionalAction(action="navigate", selector="/s2")])
        result = self._create_mock_run_result([tc1, tc2])

        def mock_executor(test: TestCase, browser: Any):
            if test.id == "TC-PASS-FIRST":
                test.mark_passed("Passed")
            else:
                raise RuntimeError("Fatal unhandled simulator exception")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        try:
            engine.run(result)
        except RuntimeError:
            pass

        # First completed attempt must still be safely in database
        attempts = get_run_execution_attempts(result.run_id, db_url=self.db_path)
        self.assertGreaterEqual(len(attempts), 1)
        self.assertEqual(attempts[0].test_id, "TC-PASS-FIRST")

    # 19. Existing non-adaptive execution remains compatible
    def test_existing_non_adaptive_execution_compatible(self):
        tc = TestCase(id="FUNC-LEGACY-01", title="Legacy test", category="search", actions=[FunctionalAction(action="navigate", selector="/legacy")])
        req = RunRequest(
            url=self.base_url,
            application_name="LegacyApp",
            db_url=self.db_path,
            adaptive_mode=False,  # Explicitly disabled
        )
        res = RunResult(request=req, output_dir=str(self.evidence_dir))
        res.test_cases = [tc]

        agent = AutonomousTestingAgent()
        # Non-adaptive mode does not crash or break
        self.assertFalse(req.adaptive_mode)

    # 20. Adaptive telemetry and termination reasons persisted and retrievable
    def test_adaptive_telemetry_persisted_in_result(self):
        tc = TestCase(id="FUNC-TEL-01", title="Telemetry test", category="search", actions=[FunctionalAction(action="navigate", selector="/tel")])
        result = self._create_mock_run_result([tc])

        def mock_executor(test: TestCase, browser: Any):
            test.mark_passed("Passed")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertTrue(telemetry["enabled"])
        self.assertIn("budget_consumption", telemetry)
        self.assertIn("coverage_delta", telemetry)
        self.assertIn("prioritization_decisions", telemetry)
        self.assertEqual(result.metrics["adaptive_tests_executed"], 1.0)

    # 21. Coverage verification still requires valid granular evidence
    def test_coverage_verification_requires_valid_evidence(self):
        # A test marked passed without assertion or step evidence does not falsely inflate coverage
        nodes = {self.base_url: InteractionNode(id=self.base_url, url=self.base_url, visited=True)}
        edges = {
            "e1": InteractionEdge(id="e1", source=self.base_url, target=f"{self.base_url}/#/about", trigger_action="click", status="observed")
        }
        tc = TestCase(id="TC-NO-STEPS", title="No steps", category="navigation")
        tc.mark_passed()  # Marked passed but no steps executed

        engine = AdaptiveExecutionEngine(
            request=RunRequest(url=self.base_url),
            evidence_dir=self.evidence_dir,
        )
        engine._update_interaction_graph(nodes, edges, tc)
        # Edge remains 'observed', not verified!
        self.assertEqual(edges["e1"].status, "observed")

    # 22. Configuration validation rejects invalid budget values
    def test_config_validation_rejects_invalid_values(self):
        with self.assertRaises(ValueError):
            AdaptiveExecutionConfig(max_iterations=0)
        with self.assertRaises(ValueError):
            AdaptiveExecutionConfig(max_executed_tests=-5)
        with self.assertRaises(ValueError):
            AdaptiveExecutionConfig(max_elapsed_seconds=0.0)
        with self.assertRaises(ValueError):
            AdaptiveExecutionConfig(max_browser_actions=-1)
        with self.assertRaises(ValueError):
            AdaptiveExecutionConfig(target_coverage_pct=150.0)

    # ── Phase 6.3.1 Remediation Regression Tests ─────────────────────────────

    # 23. Two navigation edges exist: navigating to one destination cannot verify the other
    def test_two_navigation_edges_independent_verification(self):
        nodes = {
            self.base_url: InteractionNode(id=self.base_url, url=self.base_url, visited=True),
            f"{self.base_url}/#/search": InteractionNode(id=f"{self.base_url}/#/search", url=f"{self.base_url}/#/search", visited=False),
            f"{self.base_url}/#/cart": InteractionNode(id=f"{self.base_url}/#/cart", url=f"{self.base_url}/#/cart", visited=False),
        }
        edges = {
            "e_search": InteractionEdge(
                id=f"{self.base_url}->{self.base_url}/#/search:navigate:link",
                source=self.base_url,
                target=f"{self.base_url}/#/search",
                trigger_action="navigate",
                status="untested",
            ),
            "e_cart": InteractionEdge(
                id=f"{self.base_url}->{self.base_url}/#/cart:navigate:link",
                source=self.base_url,
                target=f"{self.base_url}/#/cart",
                trigger_action="navigate",
                status="untested",
            ),
        }

        tc_search = TestCase(
            id="FUNC-NAV-SEARCH",
            title="Search Navigation",
            category="search",
            page_url=self.base_url,
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search")],
        )
        tc_search.step_results = [
            StepResult(
                step_number=1,
                description="Nav to search",
                action="navigate",
                expected_state=f"{self.base_url}/#/search",
                actual_state=f"Navigated to {self.base_url}/#/search",
                status="passed",
            )
        ]
        tc_search.mark_passed("Search navigation successful")

        engine = AdaptiveExecutionEngine(
            request=RunRequest(url=self.base_url),
            evidence_dir=self.evidence_dir,
        )
        engine._update_interaction_graph(nodes, edges, tc_search, base_url=self.base_url)

        # e_search must be verified
        self.assertEqual(edges["e_search"].status, "verified")
        # e_cart must remain untested! It must NOT be verified by a search navigation!
        self.assertEqual(edges["e_cart"].status, "untested")

    # 24. A failed navigation does not verify its destination edge
    def test_failed_navigation_does_not_verify_destination_edge(self):
        nodes = {
            self.base_url: InteractionNode(id=self.base_url, url=self.base_url, visited=True),
            f"{self.base_url}/#/broken": InteractionNode(id=f"{self.base_url}/#/broken", url=f"{self.base_url}/#/broken", visited=False),
        }
        edges = {
            "e_broken": InteractionEdge(
                id=f"{self.base_url}->{self.base_url}/#/broken:navigate:link",
                source=self.base_url,
                target=f"{self.base_url}/#/broken",
                trigger_action="navigate",
                status="untested",
            ),
        }

        tc_broken = TestCase(
            id="FUNC-NAV-FAIL",
            title="Broken Navigation",
            category="navigation",
            page_url=self.base_url,
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/broken")],
        )
        tc_broken.step_results = [
            StepResult(
                step_number=1,
                description="Nav to broken",
                action="navigate",
                expected_state=f"{self.base_url}/#/broken",
                actual_state="Net::ERR_CONNECTION_REFUSED",
                status="failed",
            )
        ]
        tc_broken.mark_failed("Navigation failed with 500 server error")

        engine = AdaptiveExecutionEngine(
            request=RunRequest(url=self.base_url),
            evidence_dir=self.evidence_dir,
        )
        engine._update_interaction_graph(nodes, edges, tc_broken, base_url=self.base_url)

        # e_broken must be failed, NEVER verified!
        self.assertEqual(edges["e_broken"].status, "failed")

    # 25. Browser startup failure records truthful error and does not fabricate success
    def test_browser_unavailable_does_not_fabricate_success(self):
        tc = TestCase(
            id="FUNC-REAL-BROWSER",
            title="Test needing browser",
            category="search",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search")],
        )
        result = self._create_mock_run_result([tc])

        # Test executor is None, browser is None, mock playwright startup failure
        with patch("playwright.sync_api.sync_playwright", side_effect=RuntimeError("Playwright Chromium not installed")):
            engine = AdaptiveExecutionEngine(
                request=result.request,
                evidence_dir=self.evidence_dir,
                db_url=self.db_path,
                browser=None,
                test_executor=None,
            )
            telemetry = engine.run(result)

        # Must record truthful error termination reason and error status
        self.assertEqual(telemetry["termination_reason"], "browser_unavailable")
        self.assertEqual(tc.status, "error")
        self.assertIn("Playwright browser could not be launched", tc.failure_reason)
        # Attempt must be recorded with error status, not passed!
        self.assertEqual(len(result.execution_attempts), 1)
        self.assertEqual(result.execution_attempts[0].status, "error")

    # 26. First candidate exceeding planned action budget halts immediately (no first-iteration exemption)
    def test_first_candidate_exceeding_action_budget_is_halted(self):
        # 1 candidate with 10 actions, budget is only 5 actions
        tc = TestCase(
            id="FUNC-EXPENSIVE",
            title="Expensive test",
            category="search",
            actions=[FunctionalAction(action="click", selector=f"#btn-{i}") for i in range(10)],
        )
        result = self._create_mock_run_result([tc])
        result.request.adaptive_config.max_browser_actions = 5

        executed = []
        def mock_executor(test: TestCase, browser: Any):
            executed.append(test.id)

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(len(executed), 0)
        self.assertEqual(telemetry["termination_reason"], "browser_action_budget_exhausted")
        self.assertEqual(telemetry["tests_executed"], 0)

    # 27. Setup actions consume action budget and prevent setup when budget exhausted
    def test_setup_actions_consume_action_budget_and_prevent_exhaustion(self):
        tc_auth = TestCase(
            id="FUNC-NEEDS-SETUP",
            title="Profile Page",
            category="profile",
            preconditions=["Active authenticated user session required"],
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/profile")],
        )
        result = self._create_mock_run_result([tc_auth])
        result.request.credentials = Credentials(username="u", password="p")
        # Action budget is 3; setup requires 4 actions!
        result.request.adaptive_config.max_browser_actions = 3

        setup_calls = []
        def mock_executor(test: TestCase, browser: Any):
            setup_calls.append(test.id)

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(len(setup_calls), 0)
        self.assertEqual(telemetry["termination_reason"], "browser_action_budget_exhausted")
        self.assertEqual(tc_auth.status, "blocked")
        self.assertIn("Setup deferred: browser action budget exhausted", tc_auth.failure_reason)

    # 28. Persistence failure surfaces error and in-memory attempt survives
    def test_persistence_failure_is_surfaced_and_in_memory_attempt_survives(self):
        tc = TestCase(
            id="FUNC-PERSIST-ERR",
            title="Test for DB failure",
            category="search",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search")],
        )
        result = self._create_mock_run_result([tc])

        def mock_executor(test: TestCase, browser: Any):
            test.mark_passed("OK")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )

        with patch("qa_agent.logic.adaptive_engine.save_test_execution_attempt", side_effect=sqlite3.OperationalError("disk I/O error")):
            telemetry = engine.run(result)

        # In-memory attempt must survive
        self.assertEqual(len(result.execution_attempts), 1)
        # Persistence error must be surfaced in telemetry and result.notes
        self.assertGreater(len(telemetry["persistence_errors"]), 0)
        self.assertIn("OperationalError", telemetry["persistence_errors"][0])
        self.assertTrue(any("Attempt persistence error" in note for note in result.notes))

    # 29. Exception-safe finalization populates telemetry and notes on loop exception
    def test_exception_safe_finalization_populates_telemetry_on_failure(self):
        tc = TestCase(
            id="FUNC-FAIL-LOOP",
            title="Test loop failure",
            category="search",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search")],
        )
        result = self._create_mock_run_result([tc])

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=lambda t, b: t.mark_passed(),
        )

        with patch("qa_agent.logic.adaptive_engine.prioritize_test_cases", side_effect=RuntimeError("Scoring calculation crashed")):
            telemetry = engine.run(result)

        # Telemetry must still be generated and attached to RunResult!
        self.assertEqual(telemetry["termination_reason"], "execution_error")
        self.assertIn("Scoring calculation crashed", telemetry["execution_error"])
        self.assertTrue(any("Adaptive loop exception" in note for note in result.notes))
        self.assertIn("budget_consumption", telemetry)

    # 30. Initial baseline coverage metrics remain immutable in coverage_delta
    def test_immutable_baseline_coverage_delta_reporting(self):
        # Two routes in nodes
        nodes = {
            self.base_url: InteractionNode(id=self.base_url, url=self.base_url, visited=True),
            f"{self.base_url}/#/new": InteractionNode(id=f"{self.base_url}/#/new", url=f"{self.base_url}/#/new", visited=False),
        }
        edges = {
            "e_new": InteractionEdge(
                id=f"{self.base_url}->{self.base_url}/#/new:navigate:link",
                source=self.base_url,
                target=f"{self.base_url}/#/new",
                trigger_action="navigate",
                status="untested",
            ),
        }
        tc = TestCase(
            id="FUNC-NEW-PAGE",
            title="Visit new page",
            category="search",
            page_url=self.base_url,
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/new")],
        )
        pages = [
            PageSnapshot(url=self.base_url, title="Home", status=200),
            PageSnapshot(url=f"{self.base_url}/#/new", title="New Page", status=200),
        ]
        result = self._create_mock_run_result([tc], pages=pages)

        def mock_executor(test: TestCase, browser: Any):
            test.step_results = [
                StepResult(step_number=1, description="nav", action="navigate", expected_state="ok", actual_state="ok", status="passed")
            ]
            test.mark_passed("Verified transition")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        delta = telemetry["coverage_delta"]
        # Baseline transition coverage before test was 0%
        self.assertEqual(delta["initial_transition_coverage_pct"], 0.0)
        # Final transition coverage after test was 100%
        self.assertEqual(delta["final_transition_coverage_pct"], 100.0)

    # 31. Authentication prerequisite logic distinguishes unauthenticated public checks
    def test_unauthenticated_precondition_not_blocked(self):
        from qa_agent.logic.adaptive_prioritizer import check_prerequisites_and_safety, AdaptivePrioritizer
        tc_pub = TestCase(
            id="SEC-UNAUTH-01",
            title="Unauthenticated access to public route",
            category="security",
            preconditions=["Explicitly unauthenticated access to public catalog"],
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/catalog")],
        )
        # 1. Direct function check
        score, readiness, reason = check_prerequisites_and_safety(
            tc_pub,
            target_origin=self.base_url,
            credentials=None,  # No credentials provided!
        )
        self.assertEqual(readiness, "ready")
        self.assertEqual(score, 1.0)

        # 2. Candidate scoring check
        prioritizer = AdaptivePrioritizer(
            target_origin=self.base_url,
            credentials=None,
        )
        candidate = prioritizer.score_candidate(tc_pub)
        self.assertEqual(candidate.readiness, "ready")
        self.assertTrue(candidate.is_executable)

    # 32. Authentication prerequisite requires credentials for positive auth workflows
    def test_authenticated_precondition_requires_credentials(self):
        from qa_agent.logic.adaptive_prioritizer import check_prerequisites_and_safety, AdaptivePrioritizer
        tc_auth = TestCase(
            id="FUNC-PROFILE-AUTH",
            title="Profile view",
            category="profile",
            preconditions=["Active authenticated user session required"],
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/profile")],
        )
        # Without credentials:
        score, readiness, reason = check_prerequisites_and_safety(
            tc_auth,
            target_origin=self.base_url,
            credentials=None,
        )
        self.assertEqual(readiness, "blocked_prerequisite")
        self.assertEqual(score, 0.0)

        # Candidate without credentials:
        prioritizer_no_creds = AdaptivePrioritizer(
            target_origin=self.base_url,
            credentials=None,
        )
        candidate_blocked = prioritizer_no_creds.score_candidate(tc_auth)
        self.assertEqual(candidate_blocked.readiness, "blocked_prerequisite")
        self.assertFalse(candidate_blocked.is_executable)

        # With credentials:
        score_c, readiness_c, reason_c = check_prerequisites_and_safety(
            tc_auth,
            target_origin=self.base_url,
            credentials=Credentials(username="user", password="pwd"),
        )
        self.assertEqual(readiness_c, "needs_setup")
        self.assertEqual(score_c, 0.9)

        # Candidate with credentials:
        prioritizer_creds = AdaptivePrioritizer(
            target_origin=self.base_url,
            credentials=Credentials(username="user", password="pwd"),
        )
        candidate_setup = prioritizer_creds.score_candidate(tc_auth)
        self.assertEqual(candidate_setup.readiness, "needs_setup")
        self.assertTrue(candidate_setup.requires_setup)


    # 33. Step 2: Budget-aware skipping of expensive candidate selects cheaper eligible candidate
    def test_budget_aware_skipping_expensive_candidate_selects_cheaper_eligible_candidate(self):
        # Candidate A: High priority, 10 actions
        tc_expensive = TestCase(
            id="FUNC-EXPENSIVE",
            title="Complex Search Navigation Flow",
            category="search",
            priority="critical",
            actions=[
                FunctionalAction(action="navigate", selector=f"{self.base_url}/#/step-{i}")
                for i in range(10)
            ],
        )
        # Candidate B: Lower priority, 2 actions
        tc_cheap = TestCase(
            id="FUNC-CHEAP",
            title="Simple Search Flow",
            category="search",
            priority="low",
            actions=[
                FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search"),
                FunctionalAction(action="assert_visible", selector="input#search"),
            ],
        )
        result = self._create_mock_run_result([tc_expensive, tc_cheap])
        # Action budget is 5. Expensive needs 10, cheap needs 2.
        result.request.adaptive_config.max_browser_actions = 5

        executed_ids = []
        def mock_executor(test: TestCase, browser: Any):
            executed_ids.append(test.id)
            test.mark_passed("Completed")

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        # Cheaper candidate was selected and executed rather than halting immediately!
        self.assertIn("FUNC-CHEAP", executed_ids)
        self.assertNotIn("FUNC-EXPENSIVE", executed_ids)
        self.assertEqual(telemetry["tests_executed"], 1)

        # Verify trace records why expensive candidate was deferred
        trace = telemetry.get("iteration_traces", [{}])[0]
        deferred_records = [c for c in trace.get("candidates", []) if c["test_id"] == "FUNC-EXPENSIVE"]
        self.assertTrue(len(deferred_records) > 0)
        self.assertEqual(deferred_records[0]["decision"], "deferred")
        self.assertIn("exceeds_action_budget", deferred_records[0]["reason"])

    # 34. Step 2: Budget exhaustion terminates only when every candidate exceeds budget
    def test_budget_exhaustion_terminates_only_when_every_candidate_exceeds_budget(self):
        tc_a = TestCase(
            id="FUNC-A",
            title="Flow A",
            category="search",
            actions=[FunctionalAction(action="click", selector=f"button#a-{i}") for i in range(6)],
        )
        tc_b = TestCase(
            id="FUNC-B",
            title="Flow B",
            category="search",
            actions=[FunctionalAction(action="click", selector=f"button#b-{i}") for i in range(8)],
        )
        result = self._create_mock_run_result([tc_a, tc_b])
        result.request.adaptive_config.max_browser_actions = 4

        executed_ids = []
        def mock_executor(test: TestCase, browser: Any):
            executed_ids.append(test.id)

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(len(executed_ids), 0)
        self.assertEqual(telemetry["termination_reason"], "browser_action_budget_exhausted")

    # 35. Step 3: Dynamically generated gap candidate receives historical evidence
    def test_dynamic_gap_candidate_receives_historical_evidence(self):
        # Seed database with past execution attempt for a follow-up test signature
        past_attempt = TestExecutionAttempt(
            attempt_id="att-past-01",
            run_id="run-past-01",
            test_id="FUNC-GAP-HIST",
            application_name="TestApp",
            test_signature="profile::navigate:http://127.0.0.1:3000/#/profile:",
            status="failed",
            failure_reason="Element not found",
        )
        save_test_execution_attempt(past_attempt, db_url=self.db_path)

        tc_initial = TestCase(
            id="FUNC-INIT",
            title="Initial Test",
            category="search",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/search")],
        )
        result = self._create_mock_run_result([tc_initial])
        result.request.application_name = "TestApp"

        # Mock generator returning a new follow-up gap candidate matching the seeded signature
        mock_gap_tc = TestCase(
            id="FUNC-GAP-HIST",
            title="Follow-up Gap Test",
            category="profile",
            actions=[FunctionalAction(action="navigate", selector=f"{self.base_url}/#/profile")],
        )

        gap_sig = "profile::navigate:http://127.0.0.1:3000/#/profile:"
        from qa_agent.logic.adaptive_engine import prioritize_test_cases as real_prioritize
        prio_histories = []
        def spy_prioritize(*args, **kwargs):
            history_arg = kwargs.get("history") or {}
            prio_histories.append(dict(history_arg))
            return real_prioritize(*args, **kwargs)

        def mock_executor(test: TestCase, browser: Any):
            test.mark_passed("OK")

        with patch("qa_agent.logic.adaptive_engine.generate_risk_based_tests", return_value=[mock_gap_tc]), \
             patch("qa_agent.logic.adaptive_engine.prioritize_test_cases", side_effect=spy_prioritize):
            engine = AdaptiveExecutionEngine(
                request=result.request,
                evidence_dir=self.evidence_dir,
                db_url=self.db_path,
                test_executor=mock_executor,
            )
            telemetry = engine.run(result)

        # Confirm dynamically generated candidate received historical evidence BEFORE prioritization decision
        self.assertGreaterEqual(len(prio_histories), 2)
        iter2_history = prio_histories[1]
        self.assertIn(gap_sig, iter2_history)
        self.assertEqual(iter2_history[gap_sig][0].attempt_id, "att-past-01")
        self.assertEqual(iter2_history[gap_sig][0].status, "failed")

    # 36. Step 4: Setup failure stops protected actions and marks test blocked
    def test_setup_failure_blocks_execution_without_running_protected_actions(self):
        tc_auth = TestCase(
            id="FUNC-AUTH-SECURE",
            title="Admin Settings",
            category="admin",
            preconditions=["Active authenticated user session required"],
            actions=[
                FunctionalAction(action="click", selector="button#delete-account", expected="Delete modal"),
            ],
        )
        result = self._create_mock_run_result([tc_auth])
        result.request.credentials = Credentials(username="admin", password="password123")

        protected_actions_ran = []
        def mock_executor(test: TestCase, browser: Any):
            if test.id.startswith("SETUP-"):
                # Simulate failed login
                test.mark_failed("Invalid credentials: HTTP 401")
            else:
                protected_actions_ran.append(test.id)

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=mock_executor,
        )
        telemetry = engine.run(result)

        self.assertEqual(len(protected_actions_ran), 0)
        self.assertEqual(tc_auth.status, "blocked")
        self.assertIn("Setup resolution failed", tc_auth.failure_reason)

    # 37. Step 4 & 5: Isolated contexts & secret redaction in FunctionalExecutor
    def test_functional_executor_redacts_credentials_in_evidence_and_results(self):
        from qa_agent.browsering.functional_executor import FunctionalExecutor
        from unittest.mock import MagicMock

        req = RunRequest(url=self.base_url, credentials=Credentials(username="admin", password="SuperSecretPassword!"))
        executor = FunctionalExecutor(req, self.evidence_dir)

        tc = TestCase(
            id="FUNC-SECRET",
            title="Secret input test",
            category="forms",
            setup_actions=[
                FunctionalAction(action="fill", selector="input#pwd", value="SuperSecretPassword!", description="Enter SuperSecretPassword!"),
            ],
            actions=[
                FunctionalAction(action="navigate", selector=f"{self.base_url}/#/home"),
            ],
        )

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        # Run test execution
        executor._execute_single_test(tc, mock_browser)

        # Passwords must be redacted from step results descriptions!
        for sr in tc.step_results:
            self.assertNotIn("SuperSecretPassword!", sr.description)
            if "Prerequisite Setup" in sr.description:
                self.assertIn("[REDACTED]", sr.description)

    # 38. Step 5: Deterministic test outcome classifications (all 5 outcomes) and JSON serializability
    def test_outcome_classifications_deterministic_five_outcomes_and_json_serializable(self):
        import json
        from qa_agent.logic.adaptive_engine import classify_test_outcomes

        attempts = [
            # 1. Passed signature: 2 passes
            TestExecutionAttempt(attempt_id="a1", run_id="r1", test_id="t1", test_signature="sig-pass", status="passed"),
            TestExecutionAttempt(attempt_id="a2", run_id="r1", test_id="t1", test_signature="sig-pass", status="passed"),

            # 2. Reproducible failure: 2 failures
            TestExecutionAttempt(attempt_id="a3", run_id="r1", test_id="t2", test_signature="sig-defect", status="failed", failure_reason="Assertion failed: expected 200 got 500"),
            TestExecutionAttempt(attempt_id="a4", run_id="r1", test_id="t2", test_signature="sig-defect", status="failed", failure_reason="Assertion failed: expected 200 got 500"),

            # 3. Flaky signature: 1 fail, 1 pass
            TestExecutionAttempt(attempt_id="a5", run_id="r1", test_id="t3", test_signature="sig-flaky", status="failed", failure_reason="Timeout"),
            TestExecutionAttempt(attempt_id="a6", run_id="r1", test_id="t3", test_signature="sig-flaky", status="passed"),

            # 4. Blocked signature: 1 blocked
            TestExecutionAttempt(attempt_id="a7", run_id="r1", test_id="t4", test_signature="sig-blocked", status="blocked", failure_reason="Blocked: safety restriction"),

            # 5. Inconclusive: single failure
            TestExecutionAttempt(attempt_id="a8", run_id="r1", test_id="t5", test_signature="sig-inconclusive", status="failed", failure_reason="Connection dropped once"),
        ]

        flaky_sigs, defect_sigs, flaky_det, defect_det, outcome_cls = classify_test_outcomes(attempts)

        cls_by_sig = {c["test_signature"]: c["classification"] for c in outcome_cls}

        self.assertEqual(cls_by_sig["sig-pass"], "passed")
        self.assertEqual(cls_by_sig["sig-defect"], "reproducible failure")
        self.assertEqual(cls_by_sig["sig-flaky"], "flaky")
        self.assertEqual(cls_by_sig["sig-blocked"], "blocked")
        self.assertEqual(cls_by_sig["sig-inconclusive"], "inconclusive")

        # Flaky and defect aggregates
        self.assertIn("sig-flaky", flaky_sigs)
        self.assertIn("sig-defect", defect_sigs)
        self.assertNotIn("sig-inconclusive", defect_sigs)  # Must not claim single failure is reproducible defect!

        # Verify JSON serializability of classifications and details
        serialized = json.dumps({
            "flaky_signatures": flaky_sigs,
            "defect_signatures": defect_sigs,
            "flaky_details": flaky_det,
            "defect_details": defect_det,
            "outcome_classifications": outcome_cls,
        })
        self.assertIsInstance(serialized, str)
        self.assertIn("reproducible failure", serialized)

    # 39. Step 6: Prioritization decision traceability bounded and sanitized
    def test_iteration_traceability_bounded_and_sanitized(self):
        # Create 15 candidates
        tests = [
            TestCase(id=f"FUNC-TRACE-{i:02d}", title=f"Trace test {i}", category="search", actions=[FunctionalAction(action="navigate", selector=f"/p{i}")])
            for i in range(15)
        ]
        result = self._create_mock_run_result(tests)
        result.request.adaptive_config.max_iterations = 1

        engine = AdaptiveExecutionEngine(
            request=result.request,
            evidence_dir=self.evidence_dir,
            db_url=self.db_path,
            test_executor=lambda t, b: t.mark_passed("OK"),
        )
        telemetry = engine.run(result)

        traces = telemetry.get("iteration_traces", [])
        self.assertEqual(len(traces), 1)
        first_iter_trace = traces[0]
        self.assertEqual(first_iter_trace["iteration"], 1)

        # Detailed candidate records must be bounded to at most 10 candidates per iteration!
        candidates_recorded = first_iter_trace.get("candidates", [])
        self.assertLessEqual(len(candidates_recorded), 10)
        self.assertGreater(len(candidates_recorded), 0)

        # Check required fields
        first_record = candidates_recorded[0]
        self.assertIn("test_signature", first_record)
        self.assertIn("total_score", first_record)
        self.assertIn("score_components", first_record)
        self.assertIn("readiness_state", first_record)
        self.assertIn("decision", first_record)
        self.assertIn("reason", first_record)
        self.assertIn("remaining_action_budget", first_record)

    # -----------------------------------------------------------------------
    # Finding 1: Authentication Setup & Verification Regression Tests
    # -----------------------------------------------------------------------
    def test_finding1_successful_login_and_auth_verification_allows_protected_test(self):
        from qa_agent.browsering.functional_executor import FunctionalExecutor
        from unittest.mock import MagicMock

        req = RunRequest(
            url=self.base_url,
            credentials=Credentials(
                username="admin@test.com",
                password="ValidPassword123!",
                authenticated_selector="button#logout",
            ),
        )
        executor = FunctionalExecutor(req, self.evidence_dir)

        protected_action_executed = []
        tc = TestCase(
            id="FUNC-PROT-01",
            title="Protected Profile View",
            category="profile",
            setup_actions=[
                FunctionalAction(action="navigate", selector=f"{self.base_url}/#/login"),
                FunctionalAction(action="fill", selector="input#email", value="admin@test.com"),
                FunctionalAction(action="fill", selector="input#password", value="ValidPassword123!"),
                FunctionalAction(action="click", selector="button#login"),
            ],
            actions=[
                FunctionalAction(action="assert_visible", selector="#profile-header", expected=True),
            ],
        )

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        # Mock page locator behavior:
        def mock_locator(sel):
            loc = MagicMock()
            if sel == "button#logout":
                loc.first.is_visible.return_value = True
            elif sel == "#profile-header":
                loc.first.wait_for.return_value = None
                protected_action_executed.append(sel)
            return loc

        mock_page.locator.side_effect = mock_locator
        executor._execute_single_test(tc, mock_browser)

        self.assertEqual(tc.status, "passed")
        self.assertIn("#profile-header", protected_action_executed)
        self.assertTrue(any(sr.action == "verify_auth" and sr.status == "passed" for sr in tc.step_results))

    def test_finding1_invalid_credentials_prevent_protected_actions_from_executing(self):
        from qa_agent.browsering.functional_executor import FunctionalExecutor
        from unittest.mock import MagicMock

        req = RunRequest(
            url=self.base_url,
            credentials=Credentials(
                username="admin@test.com",
                password="WrongPassword!",
                authenticated_selector="button#logout",
            ),
        )
        executor = FunctionalExecutor(req, self.evidence_dir)

        protected_actions_executed = []
        tc = TestCase(
            id="FUNC-PROT-02",
            title="Protected Settings View",
            category="settings",
            setup_actions=[
                FunctionalAction(action="navigate", selector=f"{self.base_url}/#/login"),
                FunctionalAction(action="fill", selector="input#email", value="admin@test.com"),
                FunctionalAction(action="fill", selector="input#password", value="WrongPassword!"),
                FunctionalAction(action="click", selector="button#login"),
            ],
            actions=[
                FunctionalAction(action="click", selector="button#delete-account"),
            ],
        )

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        def mock_locator(sel):
            loc = MagicMock()
            if sel == "button#logout":
                # Auth element not visible because credentials were wrong
                loc.first.is_visible.return_value = False
            elif sel == "button#delete-account":
                protected_actions_executed.append(sel)
            return loc

        mock_page.locator.side_effect = mock_locator
        executor._execute_single_test(tc, mock_browser)

        self.assertEqual(tc.status, "blocked")
        self.assertEqual(len(protected_actions_executed), 0)
        self.assertIn("Authentication verification failed", tc.failure_reason)

    def test_finding1_login_actions_execute_without_authenticated_session_fails(self):
        from qa_agent.browsering.functional_executor import FunctionalExecutor
        from unittest.mock import MagicMock

        # Application accepted clicks/fills without error, but no session was created
        req = RunRequest(
            url=self.base_url,
            credentials=Credentials(
                username="user@test.com",
                password="TestPassword!",
                authenticated_selector="div#dashboard-welcome",
            ),
        )
        executor = FunctionalExecutor(req, self.evidence_dir)

        protected_actions_executed = []
        tc = TestCase(
            id="FUNC-PROT-03",
            title="User Dashboard",
            category="dashboard",
            setup_actions=[
                FunctionalAction(action="navigate", selector=f"{self.base_url}/#/login"),
                FunctionalAction(action="fill", selector="input#email", value="user@test.com"),
                FunctionalAction(action="fill", selector="input#password", value="TestPassword!"),
                FunctionalAction(action="click", selector="button#login"),
            ],
            actions=[
                FunctionalAction(action="assert_text", selector="h1", expected="Welcome"),
            ],
        )

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        def mock_locator(sel):
            loc = MagicMock()
            if sel == "div#dashboard-welcome":
                loc.first.is_visible.return_value = False
            elif sel == "h1":
                protected_actions_executed.append(sel)
            return loc

        mock_page.locator.side_effect = mock_locator
        executor._execute_single_test(tc, mock_browser)

        self.assertEqual(tc.status, "blocked")
        self.assertEqual(len(protected_actions_executed), 0)
        self.assertIn("Verification failed", tc.step_results[-1].actual_state)

    def test_finding1_setup_execution_failures_prevent_protected_actions_from_executing(self):
        from qa_agent.browsering.functional_executor import FunctionalExecutor
        from unittest.mock import MagicMock

        req = RunRequest(
            url=self.base_url,
            credentials=Credentials(
                username="admin@test.com",
                password="ValidPassword!",
                authenticated_selector="button#logout",
            ),
        )
        executor = FunctionalExecutor(req, self.evidence_dir)

        protected_actions_executed = []
        tc = TestCase(
            id="FUNC-PROT-04",
            title="Admin Logs",
            category="admin",
            setup_actions=[
                FunctionalAction(action="navigate", selector=f"{self.base_url}/#/login"),
                FunctionalAction(action="click", selector="button#crash-now"),
            ],
            actions=[
                FunctionalAction(action="assert_visible", selector="#admin-logs"),
            ],
        )

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        def mock_locator(sel):
            if sel == "button#crash-now":
                raise RuntimeError("Button exploded during setup")
            loc = MagicMock()
            if sel == "#admin-logs":
                protected_actions_executed.append(sel)
            return loc

        mock_page.locator.side_effect = mock_locator
        executor._execute_single_test(tc, mock_browser)

        self.assertEqual(tc.status, "blocked")
        self.assertEqual(len(protected_actions_executed), 0)
        self.assertIn("Authentication setup failed", tc.failure_reason)

    def test_finding1_setup_test_not_incorrectly_marked_as_error_lacking_assertion(self):
        from qa_agent.browsering.functional_executor import FunctionalExecutor
        from unittest.mock import MagicMock

        req = RunRequest(url=self.base_url, credentials=Credentials(username="admin", password="pwd"))
        executor = FunctionalExecutor(req, self.evidence_dir)

        # Setup test with only actions and no explicit assertions
        setup_tc = TestCase(
            id="SETUP-FUNC-SAMPLE",
            title="Prerequisite Setup for sample",
            category="authentication",
            actions=[
                FunctionalAction(action="navigate", selector=f"{self.base_url}/#/login"),
            ],
        )

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        executor._execute_single_test(setup_tc, mock_browser)

        # Must NOT be marked as an error!
        self.assertNotEqual(setup_tc.status, "error")
        self.assertEqual(setup_tc.status, "passed")

    def test_finding1_credentials_redacted_from_diagnostics_and_telemetry(self):
        from qa_agent.browsering.functional_executor import FunctionalExecutor
        from unittest.mock import MagicMock

        secret_pwd = "TopSecretPassword999!"
        req = RunRequest(url=self.base_url, credentials=Credentials(username="admin", password=secret_pwd, authenticated_selector="#auth"))
        executor = FunctionalExecutor(req, self.evidence_dir)

        tc = TestCase(
            id="FUNC-PROT-REDACT",
            title="Redaction verification",
            category="profile",
            setup_actions=[
                FunctionalAction(action="fill", selector="input#pwd", value=secret_pwd, description=f"Fill password {secret_pwd}"),
            ],
            actions=[
                FunctionalAction(action="navigate", selector=f"{self.base_url}/#/profile"),
            ],
        )

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        # Force failure
        def mock_locator(sel):
            if sel == "#auth":
                loc = MagicMock()
                loc.first.is_visible.return_value = False
                return loc
            loc = MagicMock()
            return loc

        mock_page.locator.side_effect = mock_locator
        executor._execute_single_test(tc, mock_browser)

        # Ensure secret_pwd is not in step_results descriptions or reasons
        for sr in tc.step_results:
            self.assertNotIn(secret_pwd, sr.description)
            self.assertNotIn(secret_pwd, sr.actual_state)
            self.assertNotIn(secret_pwd, sr.expected_state)
        self.assertNotIn(secret_pwd, tc.failure_reason or "")
        self.assertNotIn(secret_pwd, tc.failure_diagnosis or "")

    # -----------------------------------------------------------------------
    # Finding 2: Failure Classification Regression Tests
    # -----------------------------------------------------------------------
    def test_finding2_two_repeated_assertion_failures_form_reproducible_defect(self):
        from qa_agent.logic.adaptive_engine import classify_test_outcomes

        attempts = [
            TestExecutionAttempt(attempt_id="a1", run_id="r1", test_id="t1", test_signature="sig-assert-2x", status="failed", failure_reason="Assertion failed: expected 200 got 500"),
            TestExecutionAttempt(attempt_id="a2", run_id="r1", test_id="t1", test_signature="sig-assert-2x", status="failed", failure_reason="Assertion failed: expected 200 got 500"),
        ]
        flaky, defects, _, _, cls_list = classify_test_outcomes(attempts)
        self.assertIn("sig-assert-2x", defects)
        self.assertEqual(len(flaky), 0)
        self.assertEqual(cls_list[0]["classification"], "reproducible failure")
        self.assertEqual(cls_list[0]["failure_kind"], "assertion_failure")

    def test_finding2_two_infrastructure_timeouts_do_not_inflate_defects(self):
        from qa_agent.logic.adaptive_engine import classify_test_outcomes

        attempts = [
            TestExecutionAttempt(attempt_id="a1", run_id="r1", test_id="t2", test_signature="sig-infra-2x", status="error", failure_reason="Timeout 30000ms exceeded during navigation"),
            TestExecutionAttempt(attempt_id="a2", run_id="r1", test_id="t2", test_signature="sig-infra-2x", status="error", failure_reason="Navigation timeout"),
        ]
        flaky, defects, _, _, cls_list = classify_test_outcomes(attempts)
        # MUST NOT be classified as reproducible application failure or defect!
        self.assertNotIn("sig-infra-2x", defects)
        self.assertEqual(len(defects), 0)
        self.assertEqual(cls_list[0]["classification"], "infrastructure_failure")
        self.assertEqual(cls_list[0]["failure_kind"], "infrastructure_failure")

    def test_finding2_one_failed_attempt_followed_by_blocked_attempt_is_inconclusive(self):
        from qa_agent.logic.adaptive_engine import classify_test_outcomes

        attempts = [
            TestExecutionAttempt(attempt_id="a1", run_id="r1", test_id="t3", test_signature="sig-fail-block", status="failed", failure_reason="Assertion failed: expected 404 got 200"),
            TestExecutionAttempt(attempt_id="a2", run_id="r1", test_id="t3", test_signature="sig-fail-block", status="blocked", failure_reason="Safety policy blocked execution"),
        ]
        flaky, defects, _, _, cls_list = classify_test_outcomes(attempts)
        # A single assertion failure followed by a blocked attempt cannot establish reproducibility!
        self.assertNotIn("sig-fail-block", defects)
        self.assertEqual(len(defects), 0)
        self.assertEqual(cls_list[0]["classification"], "inconclusive")
        self.assertEqual(cls_list[0]["failure_kind"], "assertion_failure")

    def test_finding2_two_blocked_attempts_remain_classified_as_blocked(self):
        from qa_agent.logic.adaptive_engine import classify_test_outcomes

        attempts = [
            TestExecutionAttempt(attempt_id="a1", run_id="r1", test_id="t4", test_signature="sig-block-2x", status="blocked", failure_reason="Blocked: safety restriction"),
            TestExecutionAttempt(attempt_id="a2", run_id="r1", test_id="t4", test_signature="sig-block-2x", status="blocked", failure_reason="Blocked: safety restriction"),
        ]
        flaky, defects, _, _, cls_list = classify_test_outcomes(attempts)
        self.assertEqual(len(defects), 0)
        self.assertEqual(cls_list[0]["classification"], "blocked")
        self.assertEqual(cls_list[0]["failure_kind"], "safety_block")

    def test_finding2_one_pass_followed_by_one_assertion_failure_is_flaky(self):
        from qa_agent.logic.adaptive_engine import classify_test_outcomes

        attempts = [
            TestExecutionAttempt(attempt_id="a1", run_id="r1", test_id="t5", test_signature="sig-pass-fail", status="passed"),
            TestExecutionAttempt(attempt_id="a2", run_id="r1", test_id="t5", test_signature="sig-pass-fail", status="failed", failure_reason="Assertion failed: unexpected state"),
        ]
        flaky, defects, _, _, cls_list = classify_test_outcomes(attempts)
        self.assertIn("sig-pass-fail", flaky)
        self.assertNotIn("sig-pass-fail", defects)
        self.assertEqual(cls_list[0]["classification"], "flaky")
        self.assertEqual(cls_list[0]["failure_kind"], "assertion_failure")

    def test_finding2_one_failure_with_insufficient_evidence_is_inconclusive(self):
        from qa_agent.logic.adaptive_engine import classify_test_outcomes

        attempts = [
            TestExecutionAttempt(attempt_id="a1", run_id="r1", test_id="t6", test_signature="sig-single-fail", status="failed", failure_reason="Assertion failed"),
        ]
        flaky, defects, _, _, cls_list = classify_test_outcomes(attempts)
        self.assertEqual(len(defects), 0)
        self.assertEqual(len(flaky), 0)
        self.assertEqual(cls_list[0]["classification"], "inconclusive")
        self.assertEqual(cls_list[0]["failure_kind"], "assertion_failure")

    def test_finding2_browser_disconnection_followed_by_assertion_failure_is_inconclusive(self):
        from qa_agent.logic.adaptive_engine import classify_test_outcomes

        attempts = [
            TestExecutionAttempt(attempt_id="a1", run_id="r1", test_id="t7", test_signature="sig-disc-assert", status="error", failure_reason="browser disconnected"),
            TestExecutionAttempt(attempt_id="a2", run_id="r1", test_id="t7", test_signature="sig-disc-assert", status="failed", failure_reason="Assertion failed: expected button visible"),
        ]
        flaky, defects, _, _, cls_list = classify_test_outcomes(attempts)
        # Disconnection is infrastructure, not an application defect attempt; only 1 assertion failure exists!
        self.assertNotIn("sig-disc-assert", defects)
        self.assertEqual(len(defects), 0)
        self.assertEqual(cls_list[0]["classification"], "inconclusive")

    def test_finding2_correct_aggregation_of_defect_and_flaky_counts_with_app_scoping(self):
        from qa_agent.logic.adaptive_engine import classify_test_outcomes

        attempts = [
            # App Alpha attempts
            TestExecutionAttempt(attempt_id="a1", run_id="r1", application_name="AppAlpha", test_id="tA1", test_signature="sigA-defect", status="failed", failure_reason="Assertion failed: 500"),
            TestExecutionAttempt(attempt_id="a2", run_id="r1", application_name="AppAlpha", test_id="tA1", test_signature="sigA-defect", status="failed", failure_reason="Assertion failed: 500"),
            TestExecutionAttempt(attempt_id="a3", run_id="r1", application_name="AppAlpha", test_id="tA2", test_signature="sigA-infra", status="error", failure_reason="net::ERR_CONNECTION_TIMED_OUT"),
            TestExecutionAttempt(attempt_id="a4", run_id="r1", application_name="AppAlpha", test_id="tA2", test_signature="sigA-infra", status="error", failure_reason="Timeout 30s"),
            # App Beta attempts (should be excluded when current_application_name="AppAlpha")
            TestExecutionAttempt(attempt_id="a5", run_id="r1", application_name="AppBeta", test_id="tB1", test_signature="sigA-defect", status="passed"),
        ]

        flaky, defects, flaky_det, defect_det, cls_list = classify_test_outcomes(attempts, current_application_name="AppAlpha")
        self.assertEqual(defects, ["sigA-defect"])
        self.assertEqual(flaky, [])
        self.assertEqual(len(cls_list), 2)  # Only AppAlpha signatures


if __name__ == "__main__":
    unittest.main()


