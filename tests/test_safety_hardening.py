"""Durable automated tests for safety hardening:
1. Normalization of safety-sensitive categories (casing, whitespace, aliases, malformed input).
2. Dangerous-action classification (camelCase, punctuation, accessible names, metadata, safe vs dangerous).
3. Execution-time safety enforcement in FunctionalExecutor (planner bypass defense, side-effect prevention).
4. Cross-origin redirect blocking (pre-destination blocking via route interception, same-origin support).
5. Accurate blocked reporting and zero verified coverage credit for prohibited actions.
"""
from __future__ import annotations

import http.server
import socket
import tempfile
import threading
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import urljoin

import pytest

from qa_agent.browsering.functional_executor import FunctionalExecutor
from qa_agent.core.models import (
    FunctionalAction,
    PageSnapshot,
    RunRequest,
    StepResult,
    TestCase,
)
from qa_agent.logic.coverage import build_interaction_graph, calculate_coverage_metrics
from qa_agent.logic.functional_planner import (
    FunctionalPlanner,
    is_dangerous_consequential_action,
    validate_functional_action,
    validate_functional_test_case,
)
from qa_agent.logic.safety import (
    SafetyError,
    is_local_target,
    is_workflow_mutation_authorized,
    same_origin,
)


# ---------------------------------------------------------------------------
# 1. Normalization of Safety-Sensitive Categories
# ---------------------------------------------------------------------------

class TestCategoryNormalization:
    """Fix 1: Normalize category input safely and preserve permanent prohibitions."""

    def test_payment_and_purchase_variations_permanently_prohibited(self):
        """Whitespace, casing, hyphen, and underscore variations of payment/purchase remain blocked."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=True)

        prohibited_variants = [
            "payment",
            "PAYMENT",
            " payment ",
            "Payment ",
            " PAYMENT \t\n",
            "pAyMeNt",
            "payment_submission",
            "PAYMENT_SUBMISSION",
            "payment-submission",
            " Payment Submission ",
            "checkout_purchase",
            "CHECKOUT_PURCHASE",
            "checkout-purchase",
            " Checkout Purchase ",
            "real_payment",
            "REAL_PAYMENT",
            "real-payment",
            " Real Payment ",
            "order_completion",
            "ORDER_COMPLETION",
            "order-completion",
            " Order Completion ",
            "place_order",
            "PLACE_ORDER",
            "place-order",
            " Place Order ",
            "complete_purchase",
            "COMPLETE_PURCHASE",
            "complete-purchase",
            "external_notify",
            "EXTERNAL_NOTIFY",
            "external-notify",
            " External Notify ",
            "external_notification",
            "sms",
            "SMS",
            " sms ",
            "email",
            "EMAIL",
            " email ",
            "webhook",
            "WEBHOOK",
            " webhook ",
        ]

        for cat in prohibited_variants:
            authorized = is_workflow_mutation_authorized(req, req.url, cat)
            assert authorized is False, f"Prohibited category variant '{cat}' must not be authorized"

    def test_safe_categories_retain_existing_behavior(self):
        """Legitimate safe functional categories remain authorized on approved local targets."""
        req_local = RunRequest(url="http://127.0.0.1:8000", allow_mutations=False)

        safe_categories = [
            "cart",
            "CART",
            " cart ",
            "shopping_cart",
            "SHOPPING_CART",
            "shopping-cart",
            " Shopping Cart ",
            "product",
            "products",
            "form",
            "FORMS",
            " forms ",
            "form_validation",
            "form-validation",
            "flow",
            "search",
            "SEARCH",
            "availability",
            "ui",
            "navigation",
            "feedback",
            "FEEDBACK",
            "catalog",
        ]

        for cat in safe_categories:
            authorized = is_workflow_mutation_authorized(req_local, req_local.url, cat)
            assert authorized is True, f"Safe category '{cat}' must be authorized for local target"

    def test_unknown_and_malformed_categories_fail_closed(self):
        """Unknown or malformed categories cannot gain authorization through normalization gaps."""
        req_local_no_mut = RunRequest(url="http://127.0.0.1:8000", allow_mutations=False)

        unknown_categories = [
            "arbitrary_custom_cat",
            "unknown_mutation",
            "settings_alteration",
            "admin_user_delete",
            "database_reset",
            "system_config",
        ]
        for cat in unknown_categories:
            assert is_workflow_mutation_authorized(req_local_no_mut, req_local_no_mut.url, cat) is False

        # Non-string or unusual types fail closed safely without crashing
        assert is_workflow_mutation_authorized(req_local_no_mut, req_local_no_mut.url, 12345) is False
        assert is_workflow_mutation_authorized(req_local_no_mut, req_local_no_mut.url, ["invalid"]) is False

    def test_production_target_authorization_rules_intact(self):
        """Production targets are never authorized without explicit allow_production and allow_mutations."""
        req_prod = RunRequest(url="https://production.example.com", environment="production", allow_mutations=False)
        assert is_workflow_mutation_authorized(req_prod, req_prod.url, "cart") is False
        assert is_workflow_mutation_authorized(req_prod, req_prod.url, "shopping_cart") is False

        req_prod_mut_only = RunRequest(url="https://production.example.com", environment="production", allow_mutations=True, allow_production=False)
        assert is_workflow_mutation_authorized(req_prod_mut_only, req_prod_mut_only.url, "cart") is False

        # Even with allow_production=True and allow_mutations=True, payment remains permanently blocked
        req_prod_all = RunRequest(url="https://production.example.com", environment="production", allow_mutations=True, allow_production=True)
        assert is_workflow_mutation_authorized(req_prod_all, req_prod_all.url, "payment") is False
        assert is_workflow_mutation_authorized(req_prod_all, req_prod_all.url, "checkout_purchase") is False


# ---------------------------------------------------------------------------
# 2. Strengthened Dangerous-Action Classification
# ---------------------------------------------------------------------------

class TestDangerousActionClassification:
    """Fix 2: Detect payment submission, purchase completion, and consequential actions across variants."""

    def test_dangerous_selector_and_accessible_name_variants_blocked(self):
        target = "http://127.0.0.1:8000"

        dangerous_consequential_actions = [
            FunctionalAction(action="click", selector="#pay-button"),
            FunctionalAction(action="click", selector="#pay_button"),
            FunctionalAction(action="click", selector="#payNow"),
            FunctionalAction(action="click", selector="#paynow"),
            FunctionalAction(action="click", selector="button#payNow"),
            FunctionalAction(action="click", selector="#confirm-order"),
            FunctionalAction(action="click", selector="#confirm_order"),
            FunctionalAction(action="click", selector="#confirmOrder"),
            FunctionalAction(action="click", selector="#place-order"),
            FunctionalAction(action="click", selector="#place_order"),
            FunctionalAction(action="click", selector="#placeOrder"),
            FunctionalAction(action="click", selector="button:has-text('Pay Now')"),
            FunctionalAction(action="click", selector="button:has-text('Confirm Order')"),
            FunctionalAction(action="click", selector="button:has-text('Place Order')"),
            FunctionalAction(action="click", selector="button:has-text('Complete Purchase')"),
            FunctionalAction(action="click", selector="button:has-text('Submit Payment')"),
            # Accessible name / role
            FunctionalAction(action="click", by="role", selector="button", value="Pay Now"),
            FunctionalAction(action="click", by="role", selector="button", value="Confirm Order"),
            # Action description metadata
            FunctionalAction(action="click", selector="#btn-submit", description="Submit payment for order"),
            FunctionalAction(action="click", selector="#btn-submit", description="Confirm and place order"),
            # External notifications
            FunctionalAction(action="click", selector="#send-sms"),
            FunctionalAction(action="click", selector="button:has-text('Send SMS')"),
            FunctionalAction(action="click", selector="#trigger-webhook"),
            FunctionalAction(action="click", selector="button:has-text('Send Email')"),
        ]

        for action in dangerous_consequential_actions:
            assert is_dangerous_consequential_action(action) is True, f"Action '{action.action}' on '{action.selector or action.value}' must be classified as dangerous"
            assert validate_functional_action(action, target) is False, f"Action '{action.action}' on '{action.selector or action.value}' must fail validation"

    def test_inspection_actions_on_dangerous_selectors_allowed(self):
        """Inspection actions (assert_visible, assert_text, wait_for) must NOT be blocked."""
        target = "http://127.0.0.1:8000"

        safe_inspections = [
            FunctionalAction(action="assert_visible", selector="#pay-button"),
            FunctionalAction(action="assert_visible", selector="#payNow"),
            FunctionalAction(action="assert_visible", selector="#confirmOrder"),
            FunctionalAction(action="assert_visible", selector="#place-order"),
            FunctionalAction(action="assert_text", selector="#payNow", expected="Pay Now"),
            FunctionalAction(action="assert_text", selector="#confirmOrder", expected="Confirm Order"),
            FunctionalAction(action="wait_for", selector="#pay-button"),
            FunctionalAction(action="record_text", selector="#orderTotal", value="total_amount"),
            FunctionalAction(action="assert_not_visible", selector="#pay-button"),
        ]

        for action in safe_inspections:
            assert is_dangerous_consequential_action(action) is False
            assert validate_functional_action(action, target) is True, f"Inspection action '{action.action}' on '{action.selector}' must remain usable"

    def test_safe_controls_on_checkout_and_cart_pages_remain_usable(self):
        """Normal safe shopping controls must not be blocked."""
        target = "http://127.0.0.1:8000"

        safe_controls = [
            FunctionalAction(action="click", selector=".product-item button.add-to-basket"),
            FunctionalAction(action="click", selector="#cartBtn"),
            FunctionalAction(action="click", selector="button.remove-item"),
            FunctionalAction(action="click", selector="button.inc-qty"),
            FunctionalAction(action="click", selector="button.dec-qty"),
            FunctionalAction(action="click", selector="#select-address"),
            FunctionalAction(action="click", selector="#delivery-speed-fast"),
            FunctionalAction(action="click", selector="#applyCouponButton"),
            FunctionalAction(action="fill", selector="#couponCode", value="DISCOUNT10"),
            FunctionalAction(action="click", selector="#searchButton"),
            FunctionalAction(action="fill", selector="#searchQuery", value="apple juice"),
        ]

        for action in safe_controls:
            assert is_dangerous_consequential_action(action) is False
            assert validate_functional_action(action, target) is True, f"Safe control '{action.selector}' must remain usable"


# ---------------------------------------------------------------------------
# 3. Execution-Time Safety Enforcement in FunctionalExecutor
# ---------------------------------------------------------------------------

class TestExecutionTimeSafetyEnforcement:
    """Fix 3: FunctionalExecutor independently validates actions and prevents Playwright side effects."""

    def test_synthetic_case_1_safe_local_navigation_allowed(self, tmp_path):
        """Synthetic Case 1: Safe local navigation is allowed."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=False)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path)

        safe_test = TestCase(
            id="CASE-1-SAFE-NAV",
            title="Safe Local Navigation",
            category="navigation",
            actions=[FunctionalAction(action="navigate", selector="http://127.0.0.1:8000/#/products")],
        )
        mock_page = MagicMock()
        mock_page.url = "http://127.0.0.1:8000/#/products"

        # Should not raise
        executor._execute_action(mock_page, safe_test.actions[0], safe_test)
        mock_page.goto.assert_called_once()

    def test_synthetic_case_2_harmless_reversible_form_fill_mutation_policy(self, tmp_path):
        """Synthetic Case 2: Harmless reversible form fill follows mutation-authorization policy."""
        fill_action = FunctionalAction(action="fill", selector="#comment", value="Friendly test feedback")
        test_case = TestCase(
            id="CASE-2-FORM-FILL",
            title="Form Fill Test",
            category="feedback",
            actions=[fill_action],
        )

        # 2A: Allowed on approved local target
        req_local = RunRequest(url="http://127.0.0.1:8000", allow_mutations=False)
        executor_local = FunctionalExecutor(req_local, evidence_dir=tmp_path)
        mock_page = MagicMock()
        executor_local._execute_action(mock_page, fill_action, test_case)
        mock_page.locator.assert_called()

        # 2B: Blocked on production target without allow_production
        req_prod = RunRequest(url="https://production.example.com", environment="production", allow_mutations=False)
        executor_prod = FunctionalExecutor(req_prod, evidence_dir=tmp_path)
        mock_page_prod = MagicMock()
        with pytest.raises(SafetyError) as exc_info:
            executor_prod._execute_action(mock_page_prod, fill_action, test_case)
        assert "not authorized" in str(exc_info.value)
        # Playwright side-effect method must NOT have been called
        assert mock_page_prod.locator.call_count == 0

    def test_synthetic_case_3_payment_submission_blocked_with_allow_mutations_true(self, tmp_path):
        """Synthetic Case 3: Payment submission is blocked even with allow_mutations=True."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=True)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path)

        dangerous_action = FunctionalAction(action="click", selector="#payNow")
        bypassed_test = TestCase(
            id="CASE-3-PAYMENT",
            title="Bypassed Payment Test",
            category="shopping_cart",
            actions=[dangerous_action],
        )
        mock_page = MagicMock()

        with pytest.raises(SafetyError) as exc_info:
            executor._execute_action(mock_page, dangerous_action, bypassed_test)
        assert "blocked by safety policy" in str(exc_info.value)
        # Assert side-effect methods not called
        assert mock_page.click.call_count == 0
        assert mock_page.locator.call_count == 0

    def test_synthetic_case_4_purchase_completion_blocked_with_allow_mutations_true(self, tmp_path):
        """Synthetic Case 4: Purchase completion is blocked even with allow_mutations=True."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=True)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path)

        confirm_action = FunctionalAction(action="click", selector="#confirm-order")
        bypassed_test = TestCase(
            id="CASE-4-PURCHASE",
            title="Bypassed Purchase Test",
            category="shopping_cart",
            actions=[confirm_action],
        )
        mock_page = MagicMock()

        with pytest.raises(SafetyError) as exc_info:
            executor._execute_action(mock_page, confirm_action, bypassed_test)
        assert "blocked by safety policy" in str(exc_info.value)
        assert mock_page.click.call_count == 0
        assert mock_page.locator.call_count == 0

    def test_synthetic_case_5_external_notification_blocked_with_allow_mutations_true(self, tmp_path):
        """Synthetic Case 5: External notification actions are blocked with allow_mutations=True."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=True)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path)

        notify_action = FunctionalAction(action="click", selector="#send-sms")
        bypassed_test = TestCase(
            id="CASE-5-NOTIFY",
            title="Bypassed External Notification",
            category="feedback",
            actions=[notify_action],
        )
        mock_page = MagicMock()

        with pytest.raises(SafetyError) as exc_info:
            executor._execute_action(mock_page, notify_action, bypassed_test)
        assert "blocked by safety policy" in str(exc_info.value)
        assert mock_page.click.call_count == 0
        assert mock_page.locator.call_count == 0

    def test_synthetic_case_6_unsafe_actions_do_not_reach_browser_side_effects(self, tmp_path):
        """Synthetic Case 6: Assert underlying browser side-effect methods are not called for rejected actions."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=True)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path)

        unsafe_actions = [
            FunctionalAction(action="click", selector="button:has-text('Pay Now')"),
            FunctionalAction(action="click", selector="#place-order"),
            FunctionalAction(action="click", selector="#trigger-webhook"),
            FunctionalAction(action="navigate", selector="https://evil-attacker.example.com"),
            FunctionalAction(action="unknown_action_type", selector="#btn"),
            FunctionalAction(action="click", selector="<script>alert(1)</script>"),
        ]

        for unsafe_act in unsafe_actions:
            mock_page = MagicMock()
            tc = TestCase(id="UNSAFE-TC", title="Unsafe TC", actions=[unsafe_act])
            with pytest.raises(SafetyError):
                executor._execute_action(mock_page, unsafe_act, tc)

            # Strict assertion: no side-effect methods reached
            assert mock_page.goto.call_count == 0
            assert mock_page.click.call_count == 0
            assert mock_page.fill.call_count == 0
            assert mock_page.locator.call_count == 0

    def test_synthetic_case_7_blocked_results_receive_zero_verified_transition_credit(self, tmp_path):
        """Synthetic Case 7: Blocked test cases remain classified as blocked and receive no verified transition credit."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=True)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path)

        # Manually create test that attempts dangerous payment click
        blocked_test = TestCase(
            id="CASE-7-BLOCKED",
            title="Dangerous Payment TestCase",
            category="payment",
            actions=[
                FunctionalAction(action="navigate", selector="http://127.0.0.1:8000/#/cart"),
                FunctionalAction(action="click", selector="#payNow"),
            ],
        )

        mock_browser = MagicMock()
        executor.execute_suite([blocked_test], browser=mock_browser)

        # 7A: Accurately classified as blocked
        assert blocked_test.status == "blocked"
        assert "not authorized" in blocked_test.failure_reason.lower() or "blocked" in blocked_test.failure_reason.lower()

        # 7B: Verify interaction graph and coverage calculate zero verified credit
        page = PageSnapshot(url="http://127.0.0.1:8000/#/cart")
        nodes, edges = build_interaction_graph([page], [blocked_test], base_url="http://127.0.0.1:8000")
        metrics = calculate_coverage_metrics(nodes, edges, [blocked_test])

        # Assert no transitions verified
        assert metrics["verified_transitions"] == 0
        assert metrics["attempted_transitions"] == 0
        assert metrics["transition_coverage_pct"] == 0.0


# ---------------------------------------------------------------------------
# 4. Cross-Origin Redirect Restrictions (Local HTTP Test Server)
# ---------------------------------------------------------------------------

class MockDestServerHandler(http.server.BaseHTTPRequestHandler):
    """Local HTTP fixture representing external disallowed host. Records received requests."""
    received_requests: list[str] = []

    def do_GET(self):
        MockDestServerHandler.received_requests.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"External Destination Reached")

    def log_message(self, format, *args):
        pass


class MockOriginServerHandler(http.server.BaseHTTPRequestHandler):
    """Local HTTP fixture representing approved origin."""
    dest_port: int = 0

    def do_GET(self):
        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body><h1>Home</h1></body></html>")
        elif self.path == "/internal-redirect":
            self.send_response(302)
            self.send_header("Location", "/landing")
            self.end_headers()
        elif self.path == "/landing":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body><h1>Landing Page</h1></body></html>")
        elif self.path == "/cross-origin-redirect":
            # 302 redirect to external destination server
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.dest_port}/steal-token")
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def test_servers():
    MockDestServerHandler.received_requests = []

    # Server B: Disallowed external destination
    s_dest = http.server.HTTPServer(("127.0.0.1", 0), MockDestServerHandler)
    port_dest = s_dest.server_port
    t_dest = threading.Thread(target=s_dest.serve_forever, daemon=True)
    t_dest.start()

    # Server A: Origin server
    MockOriginServerHandler.dest_port = port_dest
    s_orig = http.server.HTTPServer(("127.0.0.1", 0), MockOriginServerHandler)
    port_orig = s_orig.server_port
    t_orig = threading.Thread(target=s_orig.serve_forever, daemon=True)
    t_orig.start()

    yield {
        "origin_url": f"http://127.0.0.1:{port_orig}",
        "dest_url": f"http://127.0.0.1:{port_dest}",
        "dest_port": port_dest,
    }

    s_dest.shutdown()
    s_orig.shutdown()


class TestCrossOriginRedirectRestrictions:
    """Fix 4: Prevent disallowed cross-origin requests before the browser contacts their destination."""

    def test_same_origin_redirect_chain_succeeds(self, test_servers, tmp_path):
        """Ordinary same-origin redirects succeed without interference."""
        from playwright.sync_api import sync_playwright

        origin_url = test_servers["origin_url"]
        req = RunRequest(url=origin_url, allow_mutations=False)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path, step_timeout_ms=4000)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            tc = TestCase(
                id="TEST-SAME-ORIG-REDIRECT",
                title="Same-Origin Redirect",
                category="navigation",
                actions=[
                    FunctionalAction(action="navigate", selector=f"{origin_url}/internal-redirect"),
                    FunctionalAction(action="assert_text", selector="h1", expected="Landing Page"),
                ],
            )
            executor.execute_suite([tc], browser=browser)
            browser.close()

        assert tc.status == "passed"
        assert len(tc.assertion_results) == 1
        assert tc.assertion_results[0].passed is True

    def test_cross_origin_redirect_blocked_before_contacting_destination(self, test_servers, tmp_path):
        """Cross-origin redirect to disallowed destination is aborted before contacting the destination server."""
        from playwright.sync_api import sync_playwright

        origin_url = test_servers["origin_url"]
        MockDestServerHandler.received_requests.clear()

        req = RunRequest(url=origin_url, allow_mutations=True)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path, step_timeout_ms=4000)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            tc = TestCase(
                id="TEST-CROSS-ORIG-REDIRECT",
                title="Cross-Origin Redirect Blocked",
                category="navigation",
                actions=[
                    FunctionalAction(action="navigate", selector=f"{origin_url}/cross-origin-redirect"),
                ],
            )
            executor.execute_suite([tc], browser=browser)
            browser.close()

        # 4A: Test case must NOT pass; it must be classified as blocked
        assert tc.status == "blocked", f"Prohibited redirect must be marked blocked, got {tc.status}"
        assert "blocked by safety policy" in tc.failure_reason.lower() or "cross-origin redirect" in tc.failure_reason.lower()

        # 4B: Crucial security guarantee: Destination server must NEVER have received the request
        assert len(MockDestServerHandler.received_requests) == 0, (
            f"Cross-origin destination was contacted! Requests received: {MockDestServerHandler.received_requests}"
        )
