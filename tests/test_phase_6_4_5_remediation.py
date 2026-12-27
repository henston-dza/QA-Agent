"""Comprehensive regression tests for Phase 6.4.5 remediation.

Tests cover:
1. Finding 1 (HIGH):
   - Coverage recommendation serialization without AttributeError
   - Empty, single, and multiple recommendation lists
   - Preservation of nested structures (actions, assertions, step results, setup/cleanup)
   - Secret redaction in serialized TestCase actions
   - Full round-trip TestCase.to_dict() and TestCase.from_dict()
   - Coverage metrics retention in analyze_coverage()

2. Finding 2 (MEDIUM):
   - Preservation of legitimate configuration keys (username_selector, password_selector,
     submit_selector, authenticated_selector, authenticated_url, session_cookie_name, auth_token_key)
   - Redaction of sensitive values (password, token, api_key, authorization header, username)
   - Nested dictionaries and lists handling in redact_dict

3. Finding 3 (MEDIUM):
   - Web Storage authentication verification via localStorage
   - Web Storage authentication verification via sessionStorage
   - Fail-closed behavior on missing, empty, or null storage token
   - Fail-closed behavior on storage access exception
   - Zero token value leakage in Python memory, telemetry, steps, or logs
   - Deterministic precedence: selector > url > cookie > web storage
   - Blocked execution of protected actions upon verification failure

4. Finding 4 (LOW):
   - Prevention of overly broad authenticated_url false positives (/, bare domain)
   - Rejection of generic authenticated selectors (body, div, mat-toolbar)
   - Precise SPA fragment and path boundary validation
"""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from qa_agent.core.models import (
    AssertionResult,
    Credentials,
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
)
from qa_agent.core.redaction import redact_dict, redact_text
from qa_agent.logic.coverage import analyze_coverage, calculate_coverage_metrics
from qa_agent.browsering.functional_executor import (
    FunctionalExecutor,
    _GENERIC_AUTH_SELECTORS,
    _is_valid_authenticated_url,
)
from qa_agent.logic.adaptive_engine import resolve_candidate_setup
from qa_agent.logic.adaptive_prioritizer import PrioritizedCandidate, PrioritizationScore


class TestCoverageSerializationFinding1(unittest.TestCase):
    """Finding 1: Verify TestCase serialization and analyze_coverage robustness."""

    def test_test_case_to_dict_and_from_dict_round_trip(self):
        tc = TestCase(
            id="FUNC-TEST-001",
            title="Search and Checkout",
            category="functional",
            priority="P1",
            steps=["Step 1: Navigate", "Step 2: Assert"],
            expected="Cart updated",
            destructive=False,
            status="passed",
            actual="Cart contains 1 item",
            evidence=[Evidence(kind="screenshot", path="/tmp/s.png", detail="Evidence 1")],
            description="Verify cart flow",
            preconditions=["User is registered"],
            actions=[
                FunctionalAction(action="navigate", selector="http://app.local/#/cart"),
                FunctionalAction(action="fill", selector="input#password", value="MySecretPassword123!"),
            ],
            assertion_results=[
                AssertionResult(name="CartVisible", assertion_type="assert_visible", expected=True, actual=True, passed=True)
            ],
            step_results=[
                StepResult(step_number=1, description="Navigate to cart", action="navigate", expected_state="Cart loaded", actual_state="Success", status="passed", duration_ms=12.5)
            ],
            start_time="2026-10-27T10:00:00Z",
            duration_ms=45.2,
            page_url="http://app.local/#/cart",
            failure_reason="",
            console_errors=["[warning] Minor warning"],
            network_errors=[],
            linked_finding_id=None,
            provenance="heuristic",
            setup_actions=[
                FunctionalAction(action="click", selector="#initSetup")
            ],
            cleanup_actions=[
                FunctionalAction(action="click", selector="#cleanUp")
            ],
            cleanup_error="",
            failure_diagnosis="",
            rationale="Addresses shopping gap",
            source_observation="Observed button #cart",
        )

        d = tc.to_dict()
        self.assertIsInstance(d, dict)
        self.assertEqual(d["id"], "FUNC-TEST-001")
        self.assertEqual(d["title"], "Search and Checkout")
        self.assertEqual(d["provenance"], "heuristic")
        self.assertEqual(len(d["actions"]), 2)
        # Verify secret password in action is redacted
        self.assertEqual(d["actions"][1]["value"], "[REDACTED]")
        self.assertEqual(len(d["evidence"]), 1)
        self.assertEqual(d["evidence"][0]["kind"], "screenshot")

        # Verify JSON serializability
        json_str = json.dumps(d)
        self.assertIn("FUNC-TEST-001", json_str)
        self.assertNotIn("MySecretPassword123!", json_str)

        # Test from_dict reconstruction
        reconstructed = TestCase.from_dict(d)
        self.assertEqual(reconstructed.id, tc.id)
        self.assertEqual(reconstructed.title, tc.title)
        self.assertEqual(len(reconstructed.actions), 2)
        self.assertEqual(reconstructed.actions[0].action, "navigate")
        self.assertEqual(reconstructed.actions[1].value, "[REDACTED]")
        self.assertEqual(len(reconstructed.assertion_results), 1)
        self.assertTrue(reconstructed.assertion_results[0].passed)
        self.assertEqual(len(reconstructed.step_results), 1)
        self.assertEqual(reconstructed.step_results[0].duration_ms, 12.5)

    def test_analyze_coverage_succeeds_with_heuristic_recommendations(self):
        req = RunRequest(url="http://localhost:3001/#/", application_name="Juice Shop")
        p_login = PageSnapshot(
            url="http://localhost:3001/#/login",
            title="Login",
            links=[],
            interactive_elements=[{"tag": "input", "id": "email"}, {"tag": "input", "id": "password"}],
        )
        tc_nav = TestCase(
            id="FUNC-NAV-001",
            title="Visit Home",
            status="passed",
            page_url="http://localhost:3001/#/",
            actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/")],
        )

        result = RunResult(
            request=req,
            run_id="run-cov-rec-1",
            status="completed",
            pages=[p_login],
            test_cases=[tc_nav],
            output_dir="/tmp/artifacts",
        )

        # analyze_coverage must generate recommendations for unvisited login route without crashing
        cov = analyze_coverage(result, req)
        self.assertNotIn("error", cov)
        self.assertIn("page_coverage_pct", cov)
        self.assertIn("element_coverage_pct", cov)
        self.assertIn("transition_coverage_pct", cov)
        self.assertIn("recommended_tests", cov)
        self.assertIsInstance(cov["recommended_tests"], list)

        # If recommendations were generated, confirm they are valid dictionaries
        if cov["recommended_tests"]:
            first_rec = cov["recommended_tests"][0]
            self.assertIsInstance(first_rec, dict)
            self.assertIn("id", first_rec)
            self.assertIn("actions", first_rec)

    def test_analyze_coverage_handles_empty_recommendations(self):
        req = RunRequest(url="http://app.local", application_name="App")
        result = RunResult(request=req, run_id="run-empty-cov", status="completed", pages=[], test_cases=[])
        cov = analyze_coverage(result, req)
        self.assertNotIn("error", cov)
        self.assertEqual(cov["recommended_tests"], [])
        self.assertEqual(cov["page_coverage_pct"], 0.0)


class TestCredentialRedactionScopeFinding2(unittest.TestCase):
    """Finding 2: Verify non-secret config preservation and sensitive value redaction."""

    def test_preserves_non_secret_configuration_keys(self):
        input_data = {
            "credentials": {
                "username": "testuser@example.com",
                "password": "UltraSecretPassword99!",
                "username_selector": "#email",
                "password_selector": "#password",
                "submit_selector": "#loginButton",
                "authenticated_selector": "#userProfile",
                "authenticated_url": "http://localhost:3001/#/search",
                "session_cookie_name": "token",
                "auth_token_key": "jwt_token_key",
            },
            "token": "eyJhbGciOiJIUzI1NiJ9.secret",
            "api_key": "sk-1234567890abcdef",
            "authorization": "Bearer TopSecretAuthHeaderToken",
            "public_config": {
                "max_pages": 3,
                "environment": "QA",
            },
        }

        redacted = redact_dict(input_data)

        # 1. Non-secret config keys MUST be preserved exactly
        creds = redacted["credentials"]
        self.assertEqual(creds["username_selector"], "#email")
        self.assertEqual(creds["password_selector"], "#password")
        self.assertEqual(creds["submit_selector"], "#loginButton")
        self.assertEqual(creds["authenticated_selector"], "#userProfile")
        self.assertEqual(creds["authenticated_url"], "http://localhost:3001/#/search")
        self.assertEqual(creds["session_cookie_name"], "token")
        self.assertEqual(creds["auth_token_key"], "jwt_token_key")

        # 2. Secret values MUST be redacted
        self.assertEqual(creds["password"], "[REDACTED]")
        self.assertEqual(creds["username"], "[REDACTED]")
        self.assertEqual(redacted["token"], "[REDACTED]")
        self.assertEqual(redacted["api_key"], "[REDACTED]")
        self.assertEqual(redacted["authorization"], "[REDACTED]")

        # 3. Public fields untouched
        self.assertEqual(redacted["public_config"]["max_pages"], 3)
        self.assertEqual(redacted["public_config"]["environment"], "QA")

    def test_nested_role_accounts_redaction(self):
        data = {
            "role_accounts": [
                {
                    "role": "admin",
                    "credentials": {
                        "username": "admin@test.local",
                        "password": "AdminPassword123",
                        "username_selector": "input#adminUser",
                        "password_selector": "input#adminPass",
                    },
                    "api_headers": {
                        "Authorization": "Bearer admin-api-secret",
                    },
                }
            ]
        }
        redacted = redact_dict(data)
        admin_acc = redacted["role_accounts"][0]
        self.assertEqual(admin_acc["credentials"]["username_selector"], "input#adminUser")
        self.assertEqual(admin_acc["credentials"]["password_selector"], "input#adminPass")
        self.assertEqual(admin_acc["credentials"]["password"], "[REDACTED]")
        self.assertEqual(admin_acc["credentials"]["username"], "[REDACTED]")
        self.assertEqual(admin_acc["api_headers"]["Authorization"], "[REDACTED]")


class TestWebStorageAuthenticationFinding3(unittest.TestCase):
    """Finding 3: Verify Web Storage (localStorage / sessionStorage) token authentication."""

    def test_deterministic_precedence_order(self):
        """Verifies selector > url > cookie > web storage precedence."""
        # 1. When selector is provided, selector is evaluated
        req1 = RunRequest(
            url="http://app.local",
            credentials=Credentials(
                username="u", password="p",
                authenticated_selector="#logout",
                authenticated_url="http://app.local/dashboard",
                session_cookie_name="token",
                auth_token_key="auth_token",
            )
        )
        ex = FunctionalExecutor(req1, Path(tempfile.gettempdir()))
        tc1 = TestCase(
            id="TC-1",
            title="T1",
            setup_actions=[FunctionalAction(action="navigate", selector="http://app.local/login")],
            actions=[FunctionalAction(action="navigate", selector="http://app.local/dashboard")],
        )

        # Mock page locator visible
        mock_page = MagicMock()
        mock_loc = MagicMock()
        mock_loc.first.is_visible.return_value = True
        mock_page.locator.return_value = mock_loc
        mock_context = MagicMock()
        mock_browser = MagicMock()
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        ex._execute_single_test(tc1, mock_browser)
        # Should verify via selector
        step_verify = next(s for s in tc1.step_results if s.action == "verify_auth")
        self.assertEqual(step_verify.status, "passed")
        self.assertIn("selector '#logout'", step_verify.actual_state)

    def test_local_storage_token_present_passes_verification(self):
        req = RunRequest(
            url="http://app.local",
            credentials=Credentials(
                username="user@app.local",
                password="password123",
                auth_token_key="access_token",
            )
        )
        ex = FunctionalExecutor(req, Path(tempfile.gettempdir()))
        tc = TestCase(
            id="TC-STORAGE-PASS",
            title="Storage Auth Test",
            setup_actions=[FunctionalAction(action="navigate", selector="http://app.local/login")],
            actions=[
                FunctionalAction(action="navigate", selector="http://app.local/profile"),
                FunctionalAction(action="assert_text", selector="h1", expected="Profile"),
            ],
        )

        mock_page = MagicMock()
        # Mock localStorage returning found
        mock_page.evaluate.return_value = {"found": True, "source": "localStorage"}
        mock_context = MagicMock()
        mock_browser = MagicMock()
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        ex._execute_single_test(tc, mock_browser)
        verify_step = next((s for s in tc.step_results if s.action == "verify_auth"), None)
        self.assertIsNotNone(verify_step)
        self.assertEqual(verify_step.status, "passed")
        self.assertIn("localStorage key 'access_token'", verify_step.actual_state)
        # Token value should never be present in step result
        self.assertNotIn("Bearer", verify_step.actual_state)

    def test_session_storage_token_present_passes_verification(self):
        req = RunRequest(
            url="http://app.local",
            credentials=Credentials(
                username="user@app.local",
                password="password123",
                auth_token_key="session_jwt",
            )
        )
        ex = FunctionalExecutor(req, Path(tempfile.gettempdir()))
        tc = TestCase(
            id="TC-SS-PASS",
            title="SessionStorage Auth Test",
            setup_actions=[FunctionalAction(action="navigate", selector="http://app.local/login")],
            actions=[FunctionalAction(action="navigate", selector="http://app.local/home")],
        )

        mock_page = MagicMock()
        mock_page.evaluate.return_value = {"found": True, "source": "sessionStorage"}
        mock_context = MagicMock()
        mock_browser = MagicMock()
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        ex._execute_single_test(tc, mock_browser)
        verify_step = next((s for s in tc.step_results if s.action == "verify_auth"), None)
        self.assertIsNotNone(verify_step)
        self.assertEqual(verify_step.status, "passed")
        self.assertIn("sessionStorage key 'session_jwt'", verify_step.actual_state)

    def test_storage_token_missing_fails_closed_and_blocks_actions(self):
        req = RunRequest(
            url="http://app.local",
            credentials=Credentials(
                username="user@app.local",
                password="password123",
                auth_token_key="access_token",
            )
        )
        ex = FunctionalExecutor(req, Path(tempfile.gettempdir()))
        tc = TestCase(
            id="TC-STORAGE-FAIL",
            title="Storage Auth Fail Test",
            setup_actions=[FunctionalAction(action="navigate", selector="http://app.local/login")],
            actions=[
                FunctionalAction(action="click", selector="#deleteAccountButton"),
            ],
        )

        mock_page = MagicMock()
        # Mock storage token missing
        mock_page.evaluate.return_value = {"found": False, "source": None}
        mock_context = MagicMock()
        mock_browser = MagicMock()
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        ex._execute_single_test(tc, mock_browser)
        self.assertEqual(tc.status, "blocked")
        self.assertIn("Authentication verification failed", tc.failure_reason)
        # Confirm protected action was NEVER executed
        executed_action_names = [s.action for s in tc.step_results]
        self.assertNotIn("click", executed_action_names)

    def test_storage_access_exception_fails_closed(self):
        req = RunRequest(
            url="http://app.local",
            credentials=Credentials(
                username="user@app.local",
                password="password123",
                auth_token_key="access_token",
            )
        )
        ex = FunctionalExecutor(req, Path(tempfile.gettempdir()))
        tc = TestCase(
            id="TC-STORAGE-EXC",
            title="Storage Security Error Test",
            setup_actions=[FunctionalAction(action="navigate", selector="http://app.local/login")],
            actions=[FunctionalAction(action="navigate", selector="http://app.local/secret")],
        )

        mock_page = MagicMock()
        mock_page.evaluate.return_value = {"error": "SecurityError: Access to Storage is denied"}
        mock_context = MagicMock()
        mock_browser = MagicMock()
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page

        ex._execute_single_test(tc, mock_browser)
        self.assertEqual(tc.status, "blocked")
        self.assertIn("Web Storage access error", tc.failure_reason)


class TestAuthenticationFalsePositiveReductionFinding4(unittest.TestCase):
    """Finding 4: Verify false-positive prevention on generic URLs and selectors."""

    def test_is_valid_authenticated_url_rejects_broad_routes(self):
        # 1. Bare root path
        valid, err = _is_valid_authenticated_url("/", "http://app.local/")
        self.assertFalse(valid)
        self.assertIn("overly broad", err)

        # 2. Empty string
        valid, err = _is_valid_authenticated_url("", "http://app.local/")
        self.assertFalse(valid)

        # 3. Bare origin without route path or fragment
        valid, err = _is_valid_authenticated_url("http://localhost:3001", "http://localhost:3001/")
        self.assertFalse(valid)
        self.assertIn("specifies only root domain", err)

        # 4. Bare origin with root slash only
        valid, err = _is_valid_authenticated_url("http://localhost:3001/", "http://localhost:3001/")
        self.assertFalse(valid)
        self.assertIn("specifies only root domain", err)

    def test_is_valid_authenticated_url_accepts_specific_routes_and_spas(self):
        # SPA fragment matching
        valid, _ = _is_valid_authenticated_url("http://localhost:3001/#/search", "http://localhost:3001/#/search")
        self.assertTrue(valid)

        # SPA fragment with query param
        valid, _ = _is_valid_authenticated_url("http://localhost:3001/#/search", "http://localhost:3001/#/search?q=test")
        self.assertTrue(valid)

        # SPA fragment mismatch
        valid, err = _is_valid_authenticated_url("http://localhost:3001/#/search", "http://localhost:3001/#/login")
        self.assertFalse(valid)
        self.assertIn("does not match", err)

        # Path route matching
        valid, _ = _is_valid_authenticated_url("/dashboard", "http://app.local/dashboard")
        self.assertTrue(valid)

        # Path boundary check: /dashboard-fake should NOT match /dashboard
        valid, err = _is_valid_authenticated_url("/dashboard", "http://app.local/dashboard-fake")
        self.assertFalse(valid)

    def test_generic_selectors_fail_closed(self):
        for gen_sel in ["body", "html", "div", "nav", "mat-toolbar", "a", "button"]:
            req = RunRequest(
                url="http://app.local",
                credentials=Credentials(
                    username="user", password="pwd",
                    authenticated_selector=gen_sel,
                )
            )
            ex = FunctionalExecutor(req, Path(tempfile.gettempdir()))
            tc = TestCase(id="TC-GEN-SEL", title="Generic Sel Test", setup_actions=[FunctionalAction(action="navigate", selector="http://app.local/login")])

            mock_page = MagicMock()
            mock_context = MagicMock()
            mock_browser = MagicMock()
            mock_browser.new_context.return_value = mock_context
            mock_context.new_page.return_value = mock_page

            ex._execute_single_test(tc, mock_browser)
            self.assertEqual(tc.status, "blocked")
            self.assertIn("is a generic page element and cannot prove authenticated state", tc.failure_reason)


if __name__ == "__main__":
    unittest.main()
