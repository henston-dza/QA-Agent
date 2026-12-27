"""Phase 7.1 Application State and Authentication Hardening Test Suite.

Verifies:
1. ApplicationState model and deterministic state fingerprinting.
2. Invariance to dynamic prices, timestamps, random nonces, and raw secrets.
3. InteractionNode and InteractionEdge backward compatibility and graph serialization.
4. Dynamic login control resolution with explicit override precedence.
5. Strict distinction between invalid credentials and uncertain authentication.
6. Mid-execution session expiration detection without infinite retry loops.
7. Fail-closed verification behavior across all verification signals.
"""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock
from pathlib import Path

from qa_agent.core.models import (
    ApplicationState,
    Credentials,
    FunctionalAction,
    InteractionEdge,
    InteractionNode,
    PageSnapshot,
    RunRequest,
    RunResult,
    TestCase,
)
from qa_agent.browsering.functional_executor import FunctionalExecutor
from qa_agent.logic.coverage import (
    analyze_coverage,
    build_interaction_graph,
    calculate_coverage_metrics,
)
from qa_agent.logic.state_intelligence import (
    canonical_state_url,
    classify_authentication_state,
    compute_state_fingerprint,
    detect_session_expiration,
    evaluate_application_state,
    extract_node_url,
    resolve_login_controls,
    DEFAULT_USERNAME_SELECTOR,
    DEFAULT_PASSWORD_SELECTOR,
    DEFAULT_SUBMIT_SELECTOR,
)


class TestPhase71StateIntelligence(unittest.TestCase):
    """Test ApplicationState representation and state fingerprinting."""

    def test_application_state_initialization_and_serialization(self):
        state = ApplicationState(
            url="http://localhost:3000/#/search",
            auth_status="authenticated",
            context_flags=["banner_dismissed", "search_expanded"],
            state_fingerprint="abc123def4567890",
            evidence=["selector 'button#logout' visible"],
            confidence=0.95,
            verification_status="verified",
        )
        data = state.to_dict()
        self.assertEqual(data["url"], "http://localhost:3000/#/search")
        self.assertEqual(data["auth_status"], "authenticated")
        self.assertEqual(data["context_flags"], ["banner_dismissed", "search_expanded"])
        self.assertEqual(data["confidence"], 0.95)
        self.assertEqual(data["verification_status"], "verified")

        restored = ApplicationState.from_dict(data)
        self.assertEqual(restored.url, state.url)
        self.assertEqual(restored.auth_status, state.auth_status)
        self.assertEqual(restored.context_flags, state.context_flags)
        self.assertEqual(restored.state_fingerprint, state.state_fingerprint)
        self.assertEqual(restored.evidence, state.evidence)
        self.assertEqual(restored.confidence, state.confidence)
        self.assertEqual(restored.verification_status, state.verification_status)

    def test_evaluate_application_state_computes_deterministic_fingerprint(self):
        state1 = evaluate_application_state(
            url="http://localhost:3000/#/products",
            auth_status="anonymous",
            context_flags=["modal_closed"],
            evidence=["anonymous route"],
            confidence=0.8,
            verification_status="verified",
            base_url="http://localhost:3000",
        )
        state2 = evaluate_application_state(
            url="http://localhost:3000/#/products",
            auth_status="anonymous",
            context_flags=["modal_closed"],
            evidence=["different evidence text"],
            confidence=0.9,
            verification_status="verified",
            base_url="http://localhost:3000",
        )
        self.assertTrue(bool(state1.state_fingerprint))
        self.assertEqual(state1.state_fingerprint, state2.state_fingerprint)

    def test_fingerprint_distinguishes_auth_statuses(self):
        url = "http://localhost:3000/#/basket"
        fp_anon = compute_state_fingerprint(url, auth_status="anonymous")
        fp_auth = compute_state_fingerprint(url, auth_status="authenticated")
        fp_exp = compute_state_fingerprint(url, auth_status="session_expired")
        fp_unk = compute_state_fingerprint(url, auth_status="unknown")

        fps = {fp_anon, fp_auth, fp_exp, fp_unk}
        self.assertEqual(len(fps), 4, "Each auth status must produce a distinct state fingerprint")

    def test_fingerprint_dynamic_value_invariance(self):
        url = "http://localhost:3000/#/search"
        # Flags containing dynamic prices, dates, timestamps, or tokens must be ignored
        flags_clean = ["search_active"]
        flags_noisy = [
            "search_active",
            "price_$1.99",
            "timestamp_2026-11-05",
            "epoch_1730793600",
            "token_444e1ba0589c3a2f9b8c1d0e",
        ]

        fp_clean = compute_state_fingerprint(url, "anonymous", flags_clean)
        fp_noisy = compute_state_fingerprint(url, "anonymous", flags_noisy)
        self.assertEqual(fp_clean, fp_noisy, "Dynamic prices, timestamps, and hashes must not alter fingerprint")

    def test_canonical_state_url_normalization(self):
        base = "http://localhost:3000"
        self.assertEqual(canonical_state_url("#/search", base), "http://localhost:3000/#/search")
        self.assertEqual(canonical_state_url("/#/search/", base), "http://localhost:3000/#/search")
        self.assertEqual(canonical_state_url("http://localhost:3000/#/basket/", base), "http://localhost:3000/#/basket")
        self.assertEqual(canonical_state_url("http://localhost:3000/api/v1/", base), "http://localhost:3000/api/v1")


class TestPhase71NodeEdgeCompatibility(unittest.TestCase):
    """Test InteractionNode and InteractionEdge backward compatibility and graph integration."""

    def test_legacy_interaction_node_instantiation_and_defaults(self):
        # Legacy positional and keyword arguments must still work without modification
        node = InteractionNode(id="n1", url="http://localhost:3000")
        self.assertEqual(node.id, "n1")
        self.assertEqual(node.url, "http://localhost:3000")
        self.assertEqual(node.auth_status, "unknown")
        self.assertEqual(node.state_fingerprint, "")
        self.assertEqual(node.context_flags, [])

    def test_interaction_node_serialization_roundtrip(self):
        node = InteractionNode(
            id="n1",
            url="http://localhost:3000/#/login",
            title="Login",
            discovered=True,
            visited=True,
            interactive_elements=[{"tag": "input", "id": "email"}],
            evidence_sources=["snapshot"],
            auth_status="anonymous",
            state_fingerprint="fp123456",
            context_flags=["login_form"],
        )
        data = node.to_dict()
        self.assertEqual(data["auth_status"], "anonymous")
        self.assertEqual(data["state_fingerprint"], "fp123456")
        self.assertEqual(data["context_flags"], ["login_form"])

        restored = InteractionNode.from_dict(data)
        self.assertEqual(restored.id, node.id)
        self.assertEqual(restored.auth_status, "anonymous")
        self.assertEqual(restored.state_fingerprint, "fp123456")
        self.assertEqual(restored.context_flags, ["login_form"])

    def test_legacy_interaction_edge_instantiation_and_defaults(self):
        edge = InteractionEdge(id="e1", source="n1", target="n2")
        self.assertEqual(edge.id, "e1")
        self.assertEqual(edge.source, "n1")
        self.assertEqual(edge.target, "n2")
        self.assertEqual(edge.trigger_action, "navigate")
        self.assertEqual(edge.source_state, "")
        self.assertEqual(edge.target_state, "")
        self.assertEqual(edge.expected_postcondition, "")

    def test_interaction_edge_serialization_roundtrip(self):
        edge = InteractionEdge(
            id="e1",
            source="n1",
            target="n2",
            trigger_action="click",
            trigger_element="button#login",
            trigger_label="Log In",
            status="verified",
            evidence="Step result passed",
            source_state="state_anon",
            target_state="state_auth",
            expected_postcondition="user_authenticated",
        )
        data = edge.to_dict()
        self.assertEqual(data["source_state"], "state_anon")
        self.assertEqual(data["target_state"], "state_auth")
        self.assertEqual(data["expected_postcondition"], "user_authenticated")

        restored = InteractionEdge.from_dict(data)
        self.assertEqual(restored.id, edge.id)
        self.assertEqual(restored.source_state, "state_anon")
        self.assertEqual(restored.target_state, "state_auth")

    def test_build_interaction_graph_populates_state_fingerprints(self):
        pages = [
            PageSnapshot(url="http://localhost:3000", title="Home", status=200, links=["http://localhost:3000/#/login"]),
            PageSnapshot(url="http://localhost:3000/#/login", title="Login", status=200),
        ]
        test_cases = [
            TestCase(
                id="TC-1",
                title="Navigate to Login",
                page_url="http://localhost:3000",
                actions=[FunctionalAction(action="navigate", selector="http://localhost:3000/#/login")],
                status="passed",
            )
        ]
        nodes, edges = build_interaction_graph(pages, test_cases, base_url="http://localhost:3000")

        self.assertIn("http://localhost:3000/", nodes)
        self.assertIn("http://localhost:3000/#/login", nodes)

        home_node = nodes["http://localhost:3000/"]
        login_node = nodes["http://localhost:3000/#/login"]

        self.assertTrue(bool(home_node.state_fingerprint))
        self.assertTrue(bool(login_node.state_fingerprint))

        # Check edge linkage
        edge = next(e for e in edges.values() if extract_node_url(e.source) == "http://localhost:3000/" and extract_node_url(e.target) == "http://localhost:3000/#/login")
        self.assertEqual(edge.source_state, home_node.state_fingerprint)
        self.assertEqual(edge.target_state, login_node.state_fingerprint)

        req = RunRequest(url="http://localhost:3000")
        res = RunResult(request=req)
        res.pages = pages
        res.test_cases = test_cases
        cov_dict = analyze_coverage(res, req)
        report_node = next(n for n in cov_dict["nodes"] if extract_node_url(n["id"]) == "http://localhost:3000/")
        self.assertIn("state_fingerprint", report_node)
        self.assertIn("auth_status", report_node)


class TestPhase71AuthenticationResolution(unittest.TestCase):
    """Test dynamic login control resolution with explicit override precedence."""

    def test_custom_selectors_take_absolute_precedence(self):
        creds = Credentials(
            username="admin@test.com",
            password="secretPassword",
            username_selector="input#customEmailField",
            password_selector="input#customPasswordField",
            submit_selector="button#customSubmitBtn",
        )
        observed_elements = [
            {"tag": "input", "id": "email", "type": "email"},
            {"tag": "input", "id": "password", "type": "password"},
            {"tag": "button", "id": "loginButton", "type": "submit"},
        ]
        ctrls = resolve_login_controls(observed_elements, creds)
        self.assertEqual(ctrls["username_selector"], "input#customEmailField")
        self.assertEqual(ctrls["password_selector"], "input#customPasswordField")
        self.assertEqual(ctrls["submit_selector"], "button#customSubmitBtn")

    def test_dynamic_resolution_from_observed_elements(self):
        creds = Credentials(username="admin@test.com", password="secretPassword")
        observed_elements = [
            {"tag": "input", "id": "mat-input-0", "type": "email", "name": "email"},
            {"tag": "input", "id": "mat-input-1", "type": "password", "name": "password"},
            {"tag": "button", "id": "loginButton", "type": "submit", "text": "Log in"},
        ]
        ctrls = resolve_login_controls(observed_elements, creds)
        self.assertEqual(ctrls["username_selector"], "#mat-input-0")
        self.assertEqual(ctrls["password_selector"], "#mat-input-1")
        self.assertEqual(ctrls["submit_selector"], "#loginButton")

    def test_fallback_to_standard_selectors_when_no_elements_observed(self):
        creds = Credentials(username="admin@test.com", password="secretPassword")
        ctrls = resolve_login_controls([], creds)
        self.assertEqual(ctrls["username_selector"], DEFAULT_USERNAME_SELECTOR)
        self.assertEqual(ctrls["password_selector"], DEFAULT_PASSWORD_SELECTOR)
        self.assertEqual(ctrls["submit_selector"], DEFAULT_SUBMIT_SELECTOR)


class TestPhase71AuthClassificationAndFailures(unittest.TestCase):
    """Test classification of auth states, distinguishing invalid credentials from uncertain auth."""

    def test_authenticated_state_confirmed_via_selector(self):
        creds = Credentials(
            username="admin@test.com",
            password="secretPassword",
            authenticated_selector="button#navbarAccount",
        )
        mock_page = MagicMock()
        mock_loc = MagicMock()
        mock_loc.first.is_visible.return_value = True
        mock_page.locator.return_value = mock_loc

        status, evidence, conf, diag = classify_authentication_state(
            mock_page,
            current_url="http://localhost:3000/#/search",
            credentials=creds,
        )
        self.assertEqual(status, "authenticated")
        self.assertGreaterEqual(conf, 0.9)
        self.assertEqual(diag, "")

    def test_invalid_credentials_diagnosed_when_error_alert_visible(self):
        creds = Credentials(
            username="admin@test.com",
            password="wrongPassword",
            authenticated_selector="button#navbarAccount",
        )
        mock_page = MagicMock()
        def mock_locator(sel):
            loc = MagicMock()
            if sel == ".mat-snack-bar-container":
                loc.first.is_visible.return_value = True
                loc.first.text_content.return_value = "Invalid email or password."
            elif sel == "button#navbarAccount":
                loc.first.is_visible.return_value = False
            else:
                loc.first.is_visible.return_value = False
            return loc

        mock_page.locator.side_effect = mock_locator

        status, evidence, conf, diag = classify_authentication_state(
            mock_page,
            current_url="http://localhost:3000/#/login",
            credentials=creds,
        )
        self.assertEqual(status, "anonymous")
        self.assertEqual(diag, "invalid_credentials")
        self.assertTrue(any("Login error banner displayed" in e for e in evidence))

    def test_uncertain_authentication_diagnosed_when_verification_signal_absent_without_error(self):
        creds = Credentials(
            username="admin@test.com",
            password="anyPassword",
            authenticated_selector="button#navbarAccount",
        )
        mock_page = MagicMock()
        def mock_locator(sel):
            loc = MagicMock()
            loc.first.is_visible.return_value = False
            loc.first.text_content.return_value = ""
            return loc

        mock_page.locator.side_effect = mock_locator

        status, evidence, conf, diag = classify_authentication_state(
            mock_page,
            current_url="http://localhost:3000/#/login",
            credentials=creds,
        )
        self.assertEqual(status, "unknown")
        self.assertEqual(diag, "uncertain_authentication")

    def test_generic_selector_rejected_as_proof(self):
        creds = Credentials(
            username="admin@test.com",
            password="anyPassword",
            authenticated_selector="button",  # overly generic!
        )
        mock_page = MagicMock()
        status, evidence, conf, diag = classify_authentication_state(
            mock_page,
            current_url="http://localhost:3000/#/search",
            credentials=creds,
        )
        self.assertEqual(status, "unknown")
        self.assertEqual(diag, "uncertain_authentication")
        self.assertTrue(any("generic" in e for e in evidence))


class TestPhase71SessionExpirationDetection(unittest.TestCase):
    """Test mid-execution session expiration detection."""

    def test_session_not_expired_if_never_authenticated(self):
        mock_page = MagicMock()
        mock_page.url = "http://localhost:3000/#/login"
        is_exp, reason = detect_session_expiration(mock_page, was_authenticated=False)
        self.assertFalse(is_exp)
        self.assertEqual(reason, "")

    def test_session_expiration_detected_on_unexpected_login_redirect(self):
        mock_page = MagicMock()
        mock_page.url = "http://localhost:3000/#/login"
        is_exp, reason = detect_session_expiration(mock_page, was_authenticated=True)
        self.assertTrue(is_exp)
        self.assertIn("unexpected redirect to login", reason)

    def test_session_expiration_detected_on_visible_expiration_alert(self):
        mock_page = MagicMock()
        mock_page.url = "http://localhost:3000/#/search"
        def mock_locator(sel):
            loc = MagicMock()
            if sel == "[role='alert']":
                loc.first.is_visible.return_value = True
                loc.first.text_content.return_value = "Your session expired. Please log in again."
            else:
                loc.first.is_visible.return_value = False
            return loc

        mock_page.locator.side_effect = mock_locator
        is_exp, reason = detect_session_expiration(mock_page, was_authenticated=True)
        self.assertTrue(is_exp)
        self.assertIn("Session expiration notice detected", reason)


class TestPhase71FunctionalExecutorIntegration(unittest.TestCase):
    """Test FunctionalExecutor handling of invalid credentials, uncertain auth, and session expiration."""

    def test_executor_invalid_credentials_marks_failed(self):
        req = RunRequest(
            url="http://localhost:3000",
            credentials=Credentials(
                username="user@test.com",
                password="WrongPassword",
                authenticated_selector="button#logout",
            ),
        )
        executor = FunctionalExecutor(req, Path("artifacts"))

        tc = TestCase(
            id="TC-AUTH-FAIL",
            title="Profile access",
            setup_actions=[
                FunctionalAction(action="navigate", selector="http://localhost:3000/#/login"),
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

        def mock_locator(sel):
            loc = MagicMock()
            if sel == ".mat-snack-bar-container":
                loc.first.is_visible.return_value = True
                loc.first.text_content.return_value = "Invalid email or password."
            elif sel == "button#logout":
                loc.first.is_visible.return_value = False
            else:
                loc.first.is_visible.return_value = False
            return loc

        mock_page.locator.side_effect = mock_locator
        executor._execute_single_test(tc, mock_browser)

        self.assertEqual(tc.status, "failed")
        self.assertEqual(tc.failure_diagnosis, "invalid_credentials")
        self.assertIn("Invalid credentials alert displayed", tc.failure_reason)

    def test_executor_uncertain_authentication_marks_blocked(self):
        req = RunRequest(
            url="http://localhost:3000",
            credentials=Credentials(
                username="user@test.com",
                password="AnyPassword",
                authenticated_selector="button#logout",
            ),
        )
        executor = FunctionalExecutor(req, Path("artifacts"))

        tc = TestCase(
            id="TC-AUTH-UNCERTAIN",
            title="Profile access",
            setup_actions=[
                FunctionalAction(action="navigate", selector="http://localhost:3000/#/login"),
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

        def mock_locator(sel):
            loc = MagicMock()
            loc.first.is_visible.return_value = False
            loc.first.text_content.return_value = ""
            return loc

        mock_page.locator.side_effect = mock_locator
        executor._execute_single_test(tc, mock_browser)

        self.assertEqual(tc.status, "blocked")
        self.assertEqual(tc.failure_diagnosis, "uncertain_authentication")
        self.assertIn("Authentication verification failed", tc.failure_reason)

    def test_executor_mid_test_session_expiration_halts_cleanly(self):
        req = RunRequest(
            url="http://localhost:3000",
            credentials=Credentials(
                username="user@test.com",
                password="CorrectPassword",
                authenticated_selector="button#logout",
            ),
        )
        executor = FunctionalExecutor(req, Path("artifacts"))

        actions_executed = []
        tc = TestCase(
            id="TC-AUTH-EXPIRED",
            title="Profile flow",
            setup_actions=[
                FunctionalAction(action="navigate", selector="http://localhost:3000/#/login"),
                FunctionalAction(action="click", selector="button#login"),
            ],
            actions=[
                FunctionalAction(action="assert_visible", selector="#step1-header", expected=True),
                FunctionalAction(action="assert_visible", selector="#step2-header", expected=True),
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
                loc.first.is_visible.return_value = True
            elif sel == "#step1-header":
                loc.first.wait_for.return_value = None
                actions_executed.append(sel)
                # After step 1 completes, simulate session expiring by redirecting to login URL
                mock_page.url = "http://localhost:3000/#/login"
            elif sel == "#step2-header":
                actions_executed.append(sel)
            else:
                loc.first.is_visible.return_value = False
            return loc

        mock_page.url = "http://localhost:3000/#/profile"
        mock_page.locator.side_effect = mock_locator
        executor._execute_single_test(tc, mock_browser)

        self.assertEqual(tc.status, "failed")
        self.assertEqual(tc.failure_diagnosis, "session_expired")
        self.assertIn("Session expired during test execution", tc.failure_reason)
        # Step 2 must never have executed because step 1 was interrupted by expiration check
        self.assertNotIn("#step2-header", actions_executed)


if __name__ == "__main__":
    unittest.main()
