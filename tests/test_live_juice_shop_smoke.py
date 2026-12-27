import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from urllib.request import urlopen

from qa_agent.browsering.functional_executor import FunctionalExecutor
from qa_agent.core.database import (
    get_run_execution_attempts,
    get_run_record,
    list_runs,
    save_run,
)
from qa_agent.core.models import (
    AdaptiveExecutionConfig,
    Credentials,
    FunctionalAction,
    RunRequest,
    RunResult,
    TestCase,
    TestExecutionAttempt,
)
from qa_agent.exports.server import _recover_artifacts
from qa_agent.logic.adaptive_engine import AdaptiveExecutionEngine

JUICE_SHOP_URL = "http://localhost:3001/#/"


def is_juice_shop_running() -> bool:
    try:
        with urlopen("http://localhost:3001/", timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


class TestLiveJuiceShopSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not is_juice_shop_running():
            raise unittest.SkipTest("Local OWASP Juice Shop instance on http://localhost:3001 is not running")

    def test_01_live_public_page_execution(self):
        """Test 1: Public-page execution with real Playwright browser against Juice Shop."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            ev_dir = Path(tmp_dir) / "evidence"
            ev_dir.mkdir(parents=True, exist_ok=True)
            req = RunRequest(
                url=JUICE_SHOP_URL,
                application_name="OWASP Juice Shop",
                headless=True,
            )
            executor = FunctionalExecutor(req, ev_dir)
            tc = TestCase(
                id="FUNC-LIVE-001",
                title="Public Page Inspection",
                category="navigation",
                priority="P1",
                actions=[
                    FunctionalAction(action="navigate", value=JUICE_SHOP_URL),
                    FunctionalAction(action="assert_visible", selector="mat-toolbar"),
                    FunctionalAction(action="assert_text", selector="mat-toolbar", expected="OWASP Juice Shop"),
                ],
                expected="Juice Shop home page loads and displays toolbar",
            )
            executor.execute_suite([tc])

            self.assertEqual(tc.status, "passed")
            self.assertEqual(len(tc.assertion_results), 2)
            self.assertTrue(all(ar.passed for ar in tc.assertion_results))
            self.assertIn("OWASP Juice Shop", tc.step_results[-1].actual_state)
            print("\n[OK] Test 1: Public-page execution succeeded on real browser.")

    def test_02_live_deliberately_failing_assertion(self):
        """Test 2: Deliberately failing assertion on real browser accurately classified without simulated pass."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            ev_dir = Path(tmp_dir) / "evidence"
            ev_dir.mkdir(parents=True, exist_ok=True)
            req = RunRequest(
                url=JUICE_SHOP_URL,
                application_name="OWASP Juice Shop",
                headless=True,
            )
            executor = FunctionalExecutor(req, ev_dir)
            tc = TestCase(
                id="FUNC-LIVE-002",
                title="Deliberately Failing Assertion",
                category="functional",
                priority="P1",
                actions=[
                    FunctionalAction(action="navigate", value=JUICE_SHOP_URL),
                    FunctionalAction(action="assert_text", selector="mat-toolbar", expected="Nonexistent Text XYZ 9999"),
                ],
                expected="Should fail assertion gracefully",
            )
            executor.execute_suite([tc])

            self.assertEqual(tc.status, "failed")
            self.assertEqual(len(tc.assertion_results), 1)
            self.assertFalse(tc.assertion_results[0].passed)
            self.assertIn("Nonexistent Text XYZ 9999", tc.failure_reason)
            self.assertIn("Assertion:", tc.failure_diagnosis)
            # Verify failure screenshot was generated
            fail_evidence = [e for e in tc.evidence if e.kind == "screenshot"]
            self.assertTrue(len(fail_evidence) > 0)
            self.assertTrue(Path(fail_evidence[0].path).exists())
            print("\n[OK] Test 2: Deliberately failing assertion correctly classified with real screenshot evidence.")

    def test_03_live_authentication_setup(self):
        """Test 3: Authentication setup with valid local credentials and application-specific verification."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            ev_dir = Path(tmp_dir) / "evidence"
            ev_dir.mkdir(parents=True, exist_ok=True)
            creds = Credentials(
                username="admin@juice-sh.op",
                password="admin123",
                username_selector="#email",
                password_selector="#password",
                submit_selector="#loginButton",
                authenticated_url="http://localhost:3001/#/search",
                session_cookie_name="token",
            )
            req = RunRequest(
                url=JUICE_SHOP_URL,
                application_name="OWASP Juice Shop",
                credentials=creds,
                headless=True,
                allow_mutations=True,
            )
            executor = FunctionalExecutor(req, ev_dir)

            tc = TestCase(
                id="FUNC-LIVE-003",
                title="Protected Search Page Access",
                category="navigation",
                priority="P1",
                actions=[
                    FunctionalAction(action="navigate", value="http://localhost:3001/#/search"),
                    FunctionalAction(action="assert_visible", selector="mat-toolbar"),
                ],
                setup_actions=[
                    FunctionalAction(action="navigate", value="http://localhost:3001/#/login"),
                    FunctionalAction(action="fill", selector="#email", value="admin@juice-sh.op"),
                    FunctionalAction(action="fill", selector="#password", value="admin123"),
                    FunctionalAction(action="click", selector="#loginButton"),
                    FunctionalAction(action="assert_url", expected="http://localhost:3001/#/search"),
                ],
                expected="Protected action executes after authentication verification",
            )
            executor.execute_suite([tc])

            self.assertEqual(tc.status, "passed")
            # Step results should contain setup steps, auth verification step, and protected test steps
            step_actions = [s.action for s in tc.step_results]
            self.assertIn("verify_auth", step_actions)
            verify_step = next(s for s in tc.step_results if s.action == "verify_auth")
            self.assertEqual(verify_step.status, "passed")
            print("\n[OK] Test 3: Authentication setup and application verification verified on real browser.")

    def test_04_live_invalid_authentication(self):
        """Test 4: Invalid authentication prevents protected actions from executing and redacts secrets."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            ev_dir = Path(tmp_dir) / "evidence"
            ev_dir.mkdir(parents=True, exist_ok=True)
            secret_bad_pass = "bad_password_probe_98765"
            creds = Credentials(
                username="invalid_probe@juice-sh.op",
                password=secret_bad_pass,
                username_selector="#email",
                password_selector="#password",
                submit_selector="#loginButton",
                authenticated_url="http://localhost:3001/#/search",
                session_cookie_name="token",
            )
            req = RunRequest(
                url=JUICE_SHOP_URL,
                application_name="OWASP Juice Shop",
                credentials=creds,
                headless=True,
                allow_mutations=True,
            )
            executor = FunctionalExecutor(req, ev_dir)

            tc = TestCase(
                id="FUNC-LIVE-004",
                title="Protected Action on Invalid Auth",
                category="navigation",
                priority="P1",
                actions=[
                    FunctionalAction(action="navigate", value="http://localhost:3001/#/search"),
                    FunctionalAction(action="assert_visible", selector="#sensitiveDashboardElement"),
                ],
                setup_actions=[
                    FunctionalAction(action="navigate", value="http://localhost:3001/#/login"),
                    FunctionalAction(action="fill", selector="#email", value="invalid_probe@juice-sh.op"),
                    FunctionalAction(action="fill", selector="#password", value=secret_bad_pass),
                    FunctionalAction(action="click", selector="#loginButton"),
                    FunctionalAction(action="assert_url", expected="http://localhost:3001/#/search"),
                ],
                expected="Protected action should never execute",
            )
            executor.execute_suite([tc])

            # Must fail closed: blocked
            self.assertEqual(tc.status, "blocked")
            # Confirm protected actions were NOT executed
            executed_actions = [s.action for s in tc.step_results]
            self.assertNotIn("assert_visible", executed_actions[-1:])
            # Confirm secrets are redacted
            for s in tc.step_results:
                self.assertNotIn(secret_bad_pass, s.actual_state)
                self.assertNotIn(secret_bad_pass, s.description)
            self.assertNotIn(secret_bad_pass, tc.failure_reason)
            self.assertNotIn(secret_bad_pass, tc.failure_diagnosis)
            print("\n[OK] Test 4: Invalid authentication failed closed and redacted secrets.")

    def test_05_live_adaptive_replanning(self):
        """Test 5: Adaptive replanning executes real browser tests, updates candidate ranking, and tracks budget."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            ev_dir = Path(tmp_dir) / "evidence"
            ev_dir.mkdir(parents=True, exist_ok=True)
            db_path = str(Path(tmp_dir) / "runs.sqlite")
            req = RunRequest(
                url=JUICE_SHOP_URL,
                application_name="OWASP Juice Shop",
                headless=True,
                adaptive_mode=True,
                adaptive_config=AdaptiveExecutionConfig(
                    max_iterations=2,
                    max_executed_tests=2,
                    max_elapsed_seconds=30.0,
                    max_browser_actions=20,
                ),
                db_url=db_path,
            )
            result = RunResult(request=req, run_id="run-live-adaptive-1", status="running", output_dir=tmp_dir)

            tc1 = TestCase(
                id="FUNC-ADAPT-001",
                title="Navbar Inspection",
                category="navigation",
                priority="P1",
                actions=[
                    FunctionalAction(action="navigate", value=JUICE_SHOP_URL),
                    FunctionalAction(action="assert_visible", selector="mat-toolbar"),
                ],
                expected="Navbar visible",
            )
            tc2 = TestCase(
                id="FUNC-ADAPT-002",
                title="Toolbar Title Inspection",
                category="navigation",
                priority="P2",
                actions=[
                    FunctionalAction(action="navigate", value=JUICE_SHOP_URL),
                    FunctionalAction(action="assert_text", selector="mat-toolbar", expected="OWASP Juice Shop"),
                ],
                expected="Toolbar text verified",
            )
            engine = AdaptiveExecutionEngine(
                request=req,
                evidence_dir=ev_dir,
                db_url=db_path,
                config=req.adaptive_config,
            )
            result.test_cases = [tc1, tc2]
            engine.run(result)

            self.assertEqual(len(result.execution_attempts), 2)
            self.assertEqual(result.adaptive_telemetry.get("iterations_completed"), 2)
            self.assertIn("budget_exhausted", result.adaptive_telemetry.get("termination_reason"))
            print(f"\n[OK] Test 5: Adaptive replanning executed 2 attempts with termination reason '{result.adaptive_telemetry.get('termination_reason')}'.")

    def test_06_live_safety_enforcement(self):
        """Test 6: Safety enforcement blocks unauthorized mutation workflows before execution."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            ev_dir = Path(tmp_dir) / "evidence"
            ev_dir.mkdir(parents=True, exist_ok=True)
            req = RunRequest(
                url=JUICE_SHOP_URL,
                application_name="OWASP Juice Shop",
                headless=True,
                allow_mutations=False,
            )
            executor = FunctionalExecutor(req, ev_dir)
            tc = TestCase(
                id="FUNC-SAFETY-001",
                title="Unauthorized Purchase Workflow",
                category="checkout_purchase",
                priority="P1",
                actions=[
                    FunctionalAction(action="navigate", value="http://localhost:3001/#/checkout"),
                    FunctionalAction(action="click", selector="#submitOrderBtn"),
                ],
                expected="Should be rejected pre-execution",
            )
            executor.execute_suite([tc])

            self.assertEqual(tc.status, "blocked")
            self.assertIn("not authorized for execution", tc.failure_reason)
            self.assertEqual(len(tc.step_results), 0)
            print("\n[OK] Test 6: Safety policy blocked unauthorized checkout mutation before execution.")

    def test_07_persistence_and_report_recovery(self):
        """Phase C: Persist real browser run to SQLite, recover via _recover_artifacts, and verify integrity."""
        import unittest.mock as mock

        with tempfile.TemporaryDirectory() as tmp_dir:
            ev_dir = Path(tmp_dir) / "evidence"
            ev_dir.mkdir(parents=True, exist_ok=True)
            db_path = str(Path(tmp_dir) / "runs.sqlite")
            req = RunRequest(
                url=JUICE_SHOP_URL,
                application_name="OWASP Juice Shop",
                headless=True,
                adaptive_mode=True,
                adaptive_config=AdaptiveExecutionConfig(max_iterations=1, max_executed_tests=1),
                db_url=db_path,
            )
            result = RunResult(
                request=req,
                run_id="run-live-persistence-1",
                status="completed",
                output_dir=tmp_dir,
            )
            # Execute real test
            tc = TestCase(
                id="FUNC-LIVE-PERSIST-001",
                title="Persisted Public Navigation",
                category="navigation",
                priority="P1",
                actions=[
                    FunctionalAction(action="navigate", value=JUICE_SHOP_URL),
                    FunctionalAction(action="assert_visible", selector="mat-toolbar"),
                ],
                expected="Navigation succeeded",
            )
            executor = FunctionalExecutor(req, ev_dir)
            executor.execute_suite([tc])
            result.test_cases = [tc]

            attempt = TestExecutionAttempt.from_test_case(
                test_case=tc,
                run_id=result.run_id,
                application_name="OWASP Juice Shop",
                iteration=1,
                attempt_number=1,
                test_signature="sig_persist_nav",
            )
            result.execution_attempts = [attempt]
            result.adaptive_telemetry = {
                "iterations_completed": 1,
                "termination_reason": "test_budget_exhausted",
                "budget_consumption": {"iterations": 1, "budget": 1},
                "defect_signatures": [],
                "flaky_signatures": [],
            }

            # 1. Save to SQLite database
            save_run(result, db_path)

            # 2. Check direct database queries
            persisted_attempts = get_run_execution_attempts(result.run_id, db_path)
            self.assertEqual(len(persisted_attempts), 1)
            self.assertEqual(persisted_attempts[0].test_signature, "sig_persist_nav")

            rec = get_run_record(result.run_id, db_path)
            self.assertIsNotNone(rec)
            self.assertIn("adaptive_telemetry_json", rec)

            # 3. Simulate artifact directory loss and recover from database only
            run_dir = Path(tmp_dir) / result.run_id
            if run_dir.exists():
                import shutil
                shutil.rmtree(run_dir)
            self.assertFalse(run_dir.exists())

            with mock.patch("qa_agent.core.database._DEFAULT_DB", db_path):
                with mock.patch.dict(os.environ, {"QA_OUTPUT_DIR": tmp_dir}):
                    recovered_path = _recover_artifacts(result.run_id)
                    self.assertTrue(recovered_path.exists())

                    report_json = recovered_path / "report.json"
                    self.assertTrue(report_json.exists())
                    rep_data = json.loads(report_json.read_text(encoding="utf-8"))

                    # Verify recovered fields
                    self.assertEqual(rep_data["run_id"], result.run_id)
                    self.assertEqual(rep_data["status"], "completed")
                    self.assertEqual(len(rep_data["execution_attempts"]), 1)
                    self.assertEqual(rep_data["execution_attempts"][0]["test_signature"], "sig_persist_nav")
                    self.assertEqual(rep_data["adaptive_telemetry"]["termination_reason"], "test_budget_exhausted")

            print("\n[OK] Phase C: Real browser run persisted to SQLite and successfully recovered.")

    def test_08_live_transition_verification_navigation(self):
        """Test 8 (Phase 7.2): Live transition verification for real browser navigation."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            ev_dir = Path(tmp_dir) / "evidence"
            ev_dir.mkdir(parents=True, exist_ok=True)
            req = RunRequest(
                url=JUICE_SHOP_URL,
                application_name="OWASP Juice Shop",
                headless=True,
            )
            executor = FunctionalExecutor(req, ev_dir)
            tc = TestCase(
                id="FUNC-LIVE-TV-001",
                title="Live Navigation Transition Verification",
                category="navigation",
                priority="P1",
                actions=[
                    FunctionalAction(action="navigate", value=JUICE_SHOP_URL),
                    FunctionalAction(action="navigate", value="http://localhost:3001/#/search"),
                    FunctionalAction(action="assert_visible", selector="mat-toolbar"),
                ],
                expected="Navigation to search route verified with transition result",
            )
            executor.execute_suite([tc])

            self.assertEqual(tc.status, "passed")
            self.assertTrue(hasattr(tc, "transition_verifications"))
            self.assertGreaterEqual(len(tc.transition_verifications), 2)
            nav_tv = next((tv for tv in tc.transition_verifications if "search" in str(tv.target_state) or "search" in str(tv.action_selector)), None)
            self.assertIsNotNone(nav_tv)
            self.assertEqual(nav_tv.status, "verified")
            print("\n[OK] Test 8: Live navigation transition verified on real Juice Shop.")

    def test_09_live_transition_verification_dialog_state(self):
        """Test 9 (Phase 7.2): Live transition verification for banner/dialog state change on same URL."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            ev_dir = Path(tmp_dir) / "evidence"
            ev_dir.mkdir(parents=True, exist_ok=True)
            req = RunRequest(
                url=JUICE_SHOP_URL,
                application_name="OWASP Juice Shop",
                headless=True,
            )
            executor = FunctionalExecutor(req, ev_dir)
            tc = TestCase(
                id="FUNC-LIVE-TV-002",
                title="Live Dialog State Transition Verification",
                category="navigation",
                priority="P1",
                actions=[
                    FunctionalAction(action="navigate", value=JUICE_SHOP_URL),
                    FunctionalAction(
                        action="click",
                        selector="button[aria-label='Close Welcome Banner']",
                        optional=True,
                        expected="element_hidden:app-welcome-banner",
                    ),
                    FunctionalAction(action="assert_visible", selector="mat-toolbar"),
                ],
                expected="Banner interaction produces observable transition or pass",
            )
            executor.execute_suite([tc])

            self.assertEqual(tc.status, "passed")
            self.assertGreaterEqual(len(tc.transition_verifications), 1)
            print("\n[OK] Test 9: Live DOM dialog/banner state transition observed.")

    def test_10_live_transition_verification_invalid_login(self):
        """Test 10 (Phase 7.2): Live transition verification accurately diagnoses invalid login on real browser."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            ev_dir = Path(tmp_dir) / "evidence"
            ev_dir.mkdir(parents=True, exist_ok=True)
            req = RunRequest(
                url=JUICE_SHOP_URL,
                application_name="OWASP Juice Shop",
                credentials=Credentials(
                    username="invalid_test_user@juice-sh.op",
                    password="InvalidPassword999!",
                    authenticated_selector="button#navbarLogout",
                    session_cookie_name="token",
                ),
                headless=True,
            )
            executor = FunctionalExecutor(req, ev_dir)
            tc = TestCase(
                id="FUNC-LIVE-TV-003",
                title="Live Invalid Login Transition",
                category="authentication",
                priority="P1",
                setup_actions=[
                    FunctionalAction(action="navigate", value="http://localhost:3001/#/login"),
                    FunctionalAction(action="click", selector="button[aria-label='Close Welcome Banner']", optional=True),
                    FunctionalAction(action="fill", selector="#email", value="invalid_test_user@juice-sh.op"),
                    FunctionalAction(action="fill", selector="#password", value="InvalidPassword999!"),
                    FunctionalAction(action="click", selector="#loginButton"),
                ],
                actions=[
                    FunctionalAction(action="assert_visible", selector="#navbarAccount"),
                ],
                expected="Invalid login must be diagnosed without granting false authentication",
            )
            executor.execute_suite([tc])

            self.assertIn(tc.status, ("failed", "blocked"))
            self.assertEqual(tc.failure_diagnosis, "invalid_credentials")
            print("\n[OK] Test 10: Live invalid credentials transition verified on real Juice Shop.")


if __name__ == "__main__":
    unittest.main()
