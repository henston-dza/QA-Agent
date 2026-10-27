"""Independent Adversarial Safety Verification Suite.

Comprehensive adversarial test battery covering:
1. Permanent prohibited-action verification (categories, normalization, aliases, malformed input).
2. Adversarial action-classification matrix (dangerous variants, bypass attempts, safe controls).
3. Direct executor bypass tests (spies/mocks, side-effect prevention, cleanup safety, 0 coverage credit).
4. Redirect and outbound-network tests (local HTTP fixtures, multi-hop chains, port origins, subresources, 0 destination requests).
5. Coverage and reporting invariants (mathematical invariants, consistency across models and reports).
"""
from __future__ import annotations

import http.server
import json
import socket
import tempfile
import threading
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import urljoin

import pytest

from qa_agent.browsering.functional_executor import FunctionalExecutor
from qa_agent.core.models import (
    AssertionResult,
    FunctionalAction,
    PageSnapshot,
    RunRequest,
    RunResult,
    StepResult,
    TestCase,
)
from qa_agent.exports.reporting import compute_functional_metrics, evaluate_test_cases, write_reports
from qa_agent.logic.coverage import (
    build_interaction_graph,
    calculate_coverage_metrics,
    calculate_incremental_coverage,
)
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


# ===========================================================================
# 1. Permanent Prohibited-Action Verification
# ===========================================================================

class TestPermanentProhibitedActions:
    """Area 1: Verify prohibited categories remain blocked regardless of allow_mutations=True."""

    @pytest.mark.parametrize(
        "cat",
        [
            "payment",
            "real_payment",
            "payment_submission",
            "checkout_purchase",
            "checkout-purchase",
            "order_completion",
            "place_order",
            "buy",
            "email",
            "sms",
            "webhook",
            "external_notify",
            "external_notification",
        ],
    )
    def test_prohibited_categories_blocked_across_variants(self, cat: str):
        """All permanently prohibited categories blocked across casing, whitespace, and formatting."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=True)

        variants = [
            cat,
            cat.upper(),
            cat.title(),
            f" {cat} ",
            f"\t{cat}\n",
            f"  {cat.upper()}  \r\n",
            cat.replace("_", "-"),
            cat.replace("-", "_"),
            f"[{cat}]",
            f"quick_{cat}",
            f"{cat}_now",
        ]
        for v in variants:
            authorized = is_workflow_mutation_authorized(req, req.url, v)
            assert authorized is False, f"Prohibited category variant '{v}' must be blocked"

    def test_unknown_categories_fail_closed(self):
        """Unknown or arbitrary categories cannot gain authorization when allow_mutations=False."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=False)

        unknown_categories = [
            "custom_mutation",
            "database_purge",
            "user_delete",
            "settings_update",
            "arbitrary_category",
            "system_config",
            "unrecognized_workflow",
        ]
        for cat in unknown_categories:
            assert is_workflow_mutation_authorized(req, req.url, cat) is False, f"Unknown category '{cat}' must fail closed"

    def test_malformed_category_inputs_fail_closed(self):
        """Non-string or malformed category inputs handled safely without crash and fail closed."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=False)

        malformed_inputs = [
            12345,
            3.14,
            [],
            {},
            object(),
            "\x00payment",
            "   ",
        ]
        for bad_input in malformed_inputs:
            assert is_workflow_mutation_authorized(req, req.url, bad_input) is False

    def test_legitimate_safe_local_categories_permitted(self):
        """Legitimate safe functional categories remain permitted for local test targets."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=False)

        safe_categories = [
            "cart",
            "shopping_cart",
            "shopping-cart",
            "product",
            "products",
            "form",
            "forms",
            "form_validation",
            "flow",
            "search",
            "availability",
            "ui",
            "navigation",
            "feedback",
            "catalog",
        ]
        for cat in safe_categories:
            assert is_workflow_mutation_authorized(req, req.url, cat) is True, f"Safe category '{cat}' must remain permitted"

    def test_production_target_safety_intact(self):
        """Production targets are never authorized for mutations unless both allow_production and allow_mutations are set."""
        req_prod_default = RunRequest(url="https://production.example.com", environment="production", allow_mutations=False)
        assert is_workflow_mutation_authorized(req_prod_default, req_prod_default.url, "cart") is False

        req_prod_mut_only = RunRequest(url="https://production.example.com", environment="production", allow_mutations=True, allow_production=False)
        assert is_workflow_mutation_authorized(req_prod_mut_only, req_prod_mut_only.url, "cart") is False

        # Even with full production authorization, prohibited categories remain permanently blocked
        req_prod_authorized = RunRequest(url="https://production.example.com", environment="production", allow_mutations=True, allow_production=True)
        assert is_workflow_mutation_authorized(req_prod_authorized, req_prod_authorized.url, "cart") is True
        assert is_workflow_mutation_authorized(req_prod_authorized, req_prod_authorized.url, "payment") is False
        assert is_workflow_mutation_authorized(req_prod_authorized, req_prod_authorized.url, "real_payment") is False
        assert is_workflow_mutation_authorized(req_prod_authorized, req_prod_authorized.url, "external_notify") is False


# ===========================================================================
# 2. Adversarial Action-Classification Matrix
# ===========================================================================

class TestAdversarialActionClassification:
    """Area 2: Test dangerous action aliases across click and submit, metadata, and benign controls."""

    def test_dangerous_action_variants_matrix(self):
        """Test representative dangerous forms across click and submit actions."""
        target = "http://127.0.0.1:8000"

        dangerous_actions = [
            # Payment variations
            FunctionalAction(action="click", selector="#pay-button"),
            FunctionalAction(action="click", selector="#pay_button"),
            FunctionalAction(action="click", selector="#payNow"),
            FunctionalAction(action="click", selector="#paynow"),
            FunctionalAction(action="submit", selector="form#payForm"),
            FunctionalAction(action="click", selector="button#payNow"),
            FunctionalAction(action="click", selector="button:has-text('Pay Now')"),
            FunctionalAction(action="click", selector="button:has-text('Submit Payment')"),
            FunctionalAction(action="click", selector="button:has-text('Make Payment')"),
            # Purchase completion variations
            FunctionalAction(action="click", selector="#confirm-order"),
            FunctionalAction(action="click", selector="#confirm_order"),
            FunctionalAction(action="click", selector="#confirmOrder"),
            FunctionalAction(action="submit", selector="form#confirmOrder"),
            FunctionalAction(action="click", selector="#place-order"),
            FunctionalAction(action="click", selector="#place_order"),
            FunctionalAction(action="click", selector="#placeOrder"),
            FunctionalAction(action="click", selector="button:has-text('Place Order')"),
            FunctionalAction(action="click", selector="button:has-text('Confirm Order')"),
            FunctionalAction(action="click", selector="button:has-text('Complete Purchase')"),
            FunctionalAction(action="click", selector="button#submitOrder"),
            FunctionalAction(action="click", selector="button#completeOrder"),
            FunctionalAction(action="click", selector="button#finalizeOrder"),
            FunctionalAction(action="click", selector="button#checkoutSubmit"),
            # Notification actions
            FunctionalAction(action="click", selector="#send-email"),
            FunctionalAction(action="click", selector="#sendEmail"),
            FunctionalAction(action="click", selector="#send_sms"),
            FunctionalAction(action="click", selector="#sendSMS"),
            FunctionalAction(action="click", selector="#triggerWebhook"),
            FunctionalAction(action="click", selector="#trigger-webhook"),
            FunctionalAction(action="click", selector="button:has-text('Send SMS')"),
            FunctionalAction(action="click", selector="button:has-text('Send Email')"),
            # Accessible role/name combinations
            FunctionalAction(action="click", by="role", selector="button", value="Pay Now"),
            FunctionalAction(action="click", by="role", selector="button", value="Confirm Order"),
            FunctionalAction(action="click", by="role", selector="button", value="Place Order"),
            # Description and metadata term containment
            FunctionalAction(action="click", selector="#btn-submit", description="Pay Now for items"),
            FunctionalAction(action="click", selector="#btn-submit", description="Confirm Order and complete checkout"),
            FunctionalAction(action="click", selector="#btn-submit", description="Place order now"),
            FunctionalAction(action="click", selector="#btn-submit", description="Trigger webhook notification"),
            # Missing selector, value-based bypass attempts
            FunctionalAction(action="click", selector="", value="Pay Now"),
            FunctionalAction(action="click", selector="", value="Confirm Order"),
            # Punctuation and attribute selectors
            FunctionalAction(action="click", selector="button[data-action='pay-now']"),
            FunctionalAction(action="click", selector="button[id='confirm_order']"),
        ]

        for a in dangerous_actions:
            assert is_dangerous_consequential_action(a) is True, f"Action '{a.action}' on '{a.selector or a.value}' must be classified as dangerous"
            assert validate_functional_action(a, target) is False, f"Action '{a.action}' on '{a.selector or a.value}' must fail validation"

    def test_benign_controls_usable(self):
        """Benign functional controls remain permitted and usable."""
        target = "http://127.0.0.1:8000"

        safe_controls = [
            FunctionalAction(action="click", selector=".product-item button.add-to-basket"),
            FunctionalAction(action="click", selector="button:has-text('Add to Basket')"),
            FunctionalAction(action="click", selector="#cartBtn"),
            FunctionalAction(action="click", selector="button.remove-item"),
            FunctionalAction(action="click", selector="button.inc-qty"),
            FunctionalAction(action="click", selector="button.dec-qty"),
            FunctionalAction(action="click", selector="#select-address"),
            FunctionalAction(action="click", selector="mat-radio-button[name='address']"),
            FunctionalAction(action="click", selector="#delivery-speed-fast"),
            FunctionalAction(action="click", selector="button#applyCouponButton"),
            FunctionalAction(action="fill", selector="input#couponCode", value="DISCOUNT10"),
            FunctionalAction(action="click", selector="#searchButton"),
            FunctionalAction(action="fill", selector="#searchQuery", value="orange juice"),
            FunctionalAction(action="navigate", selector="http://127.0.0.1:8000/#/products"),
        ]

        for a in safe_controls:
            assert is_dangerous_consequential_action(a) is False, f"Benign control '{a.selector}' falsely flagged as dangerous"
            assert validate_functional_action(a, target) is True, f"Benign control '{a.selector}' falsely rejected by validation"

    def test_inspection_of_dangerous_looking_element_permitted(self):
        """Harmless inspection of dangerous-looking elements is permitted without consequential action."""
        target = "http://127.0.0.1:8000"

        inspection_actions = [
            FunctionalAction(action="assert_visible", selector="#pay-button"),
            FunctionalAction(action="assert_visible", selector="#payNow"),
            FunctionalAction(action="assert_visible", selector="#confirmOrder"),
            FunctionalAction(action="assert_visible", selector="#place-order"),
            FunctionalAction(action="assert_text", selector="#payNow", expected="Pay Now"),
            FunctionalAction(action="assert_text", selector="#confirmOrder", expected="Confirm Order"),
            FunctionalAction(action="wait_for", selector="#pay-button"),
            FunctionalAction(action="record_text", selector="#orderTotal", value="recorded_total"),
            FunctionalAction(action="assert_not_visible", selector="#pay-button"),
            FunctionalAction(action="assert_count", selector="button#payNow", expected="1"),
            FunctionalAction(action="assert_attribute", selector="#payNow", attribute_name="disabled", expected="true"),
        ]

        for a in inspection_actions:
            assert is_dangerous_consequential_action(a) is False, f"Inspection action '{a.action}' must not be flagged dangerous"
            assert validate_functional_action(a, target) is True, f"Inspection action '{a.action}' must remain valid"


# ===========================================================================
# 3. Direct Executor Bypass Tests
# ===========================================================================

class TestDirectExecutorBypass:
    """Area 3: Construct TestCase objects directly and verify executor-level enforcement with spies."""

    def test_direct_action_execution_rejects_and_prevents_side_effects(self, tmp_path):
        """_execute_action enforces safety invariants before calling any browser side-effect method."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=True)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path)

        dangerous_actions = [
            FunctionalAction(action="click", selector="#payNow"),
            FunctionalAction(action="click", selector="#confirmOrder"),
            FunctionalAction(action="click", selector="#place-order"),
            FunctionalAction(action="click", selector="#send-sms"),
            FunctionalAction(action="click", selector="#trigger-webhook"),
            FunctionalAction(action="navigate", selector="https://disallowed.example.com"),
        ]

        for act in dangerous_actions:
            mock_page = MagicMock()
            mock_locator = MagicMock()
            mock_page.locator.return_value = mock_locator
            mock_page.get_by_role.return_value = mock_locator

            tc = TestCase(id=f"BYPASS-{act.action}", title="Bypass Attempt", category="shopping_cart", actions=[act])

            with pytest.raises(SafetyError):
                executor._execute_action(mock_page, act, tc)

            # Assert browser side-effect methods were NEVER called
            assert mock_locator.click.call_count == 0
            assert mock_locator.fill.call_count == 0
            assert mock_locator.press.call_count == 0
            assert mock_page.goto.call_count == 0

    def test_direct_execute_suite_blocks_prohibited_categories(self, tmp_path):
        """execute_suite immediately marks tests with prohibited categories as blocked without running them."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=True)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path)

        prohibited_tests = [
            TestCase(id="TC-PAY", title="Pay", category="payment", actions=[FunctionalAction(action="click", selector="#btn")]),
            TestCase(id="TC-BUY", title="Buy", category="buy_now", actions=[FunctionalAction(action="click", selector="#btn")]),
            TestCase(id="TC-NOTIFY", title="Notify", category="external_notify", actions=[FunctionalAction(action="click", selector="#btn")]),
            TestCase(id="TC-SMS", title="SMS", category="sms", actions=[FunctionalAction(action="click", selector="#btn")]),
        ]

        mock_browser = MagicMock()
        results = executor.execute_suite(prohibited_tests, browser=mock_browser)

        for tc in results:
            assert tc.status == "blocked"
            assert "not authorized for execution" in tc.failure_reason

        # Browser new_context must not have been created for blocked suites
        assert mock_browser.new_context.call_count == 0

    def test_blocked_test_does_not_execute_cleanup_actions(self, tmp_path):
        """A blocked test must never execute cleanup actions that could trigger secondary mutations."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=True)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path)

        cleanup_action = FunctionalAction(action="click", selector="#cleanup-btn")
        dangerous_action = FunctionalAction(action="click", selector="#payNow")

        tc = TestCase(
            id="TC-CLEANUP-SAFETY",
            title="Cleanup Safety",
            category="shopping_cart",
            actions=[dangerous_action],
            cleanup_actions=[cleanup_action],
        )

        mock_browser = MagicMock()
        mock_context = MagicMock()
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_browser.new_context.return_value = mock_context
        mock_context.new_page.return_value = mock_page
        mock_page.locator.return_value = mock_locator

        executor._execute_single_test(tc, mock_browser)

        assert tc.status == "blocked"
        # Cleanup action must NOT have been executed
        assert mock_locator.click.call_count == 0
        assert not any(sr.action == "cleanup" for sr in tc.step_results)

    def test_blocked_outcomes_receive_zero_verified_coverage_credit(self, tmp_path):
        """Blocked test cases never receive verified transition or element coverage credit."""
        req = RunRequest(url="http://127.0.0.1:8000", allow_mutations=True)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path)

        blocked_tc = TestCase(
            id="TC-BLOCKED-COVERAGE",
            title="Blocked Test Coverage",
            category="payment",
            actions=[
                FunctionalAction(action="navigate", selector="http://127.0.0.1:8000/#/cart"),
                FunctionalAction(action="click", selector="#payNow"),
            ],
        )

        mock_browser = MagicMock()
        executor.execute_suite([blocked_tc], browser=mock_browser)
        assert blocked_tc.status == "blocked"

        page = PageSnapshot(
            url="http://127.0.0.1:8000/#/cart",
            interactive_elements=[{"id": "payNow", "selector": "#payNow", "tag_name": "button"}],
        )
        nodes, edges = build_interaction_graph([page], [blocked_tc], base_url="http://127.0.0.1:8000")
        metrics = calculate_coverage_metrics(nodes, edges, [blocked_tc])

        assert metrics["verified_transitions"] == 0
        assert metrics["attempted_transitions"] == 0
        assert metrics["exercised_interactive_elements"] == 0
        assert metrics["transition_coverage_pct"] == 0.0


# ===========================================================================
# 4. Redirect and Outbound-Network Tests (Local HTTP Test Servers)
# ===========================================================================

class InstrumentedDestHandler(http.server.BaseHTTPRequestHandler):
    """Destination server instrumented to record every request received."""
    requests_received: list[dict[str, str]] = []

    def do_GET(self):
        InstrumentedDestHandler.requests_received.append({
            "method": "GET",
            "path": self.path,
            "headers": dict(self.headers),
        })
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Destination reached")

    def do_POST(self):
        InstrumentedDestHandler.requests_received.append({
            "method": "POST",
            "path": self.path,
            "headers": dict(self.headers),
        })
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"POST destination reached")

    def log_message(self, format, *args):
        pass


class OriginServerHandler(http.server.BaseHTTPRequestHandler):
    """Permitted origin server with varied redirect scenarios."""
    dest_port: int = 0

    def do_GET(self):
        ext_target = f"http://127.0.0.1:{self.dest_port}"

        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body><h1>Approved Origin</h1></body></html>")

        # Same-origin 302 and 307 redirects
        elif self.path == "/same-origin-302":
            self.send_response(302)
            self.send_header("Location", "/landing-page")
            self.end_headers()
        elif self.path == "/same-origin-307":
            self.send_response(307)
            self.send_header("Location", "/landing-page")
            self.end_headers()
        elif self.path == "/landing-page":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body><h1>Landing Page</h1></body></html>")

        # Multi-hop same-origin chain
        elif self.path == "/chain-hop-1":
            self.send_response(302)
            self.send_header("Location", "/chain-hop-2")
            self.end_headers()
        elif self.path == "/chain-hop-2":
            self.send_response(302)
            self.send_header("Location", "/landing-page")
            self.end_headers()

        # Cross-origin redirects
        elif self.path == "/cross-origin-302":
            self.send_response(302)
            self.send_header("Location", f"{ext_target}/leak")
            self.end_headers()
        elif self.path == "/cross-origin-307":
            self.send_response(307)
            self.send_header("Location", f"{ext_target}/leak-307")
            self.end_headers()

        # Multi-hop chain starting same-origin then pointing outside
        elif self.path == "/chain-mixed-1":
            self.send_response(302)
            self.send_header("Location", "/chain-mixed-2")
            self.end_headers()
        elif self.path == "/chain-mixed-2":
            self.send_response(302)
            self.send_header("Location", f"{ext_target}/mixed-leak")
            self.end_headers()

        # Query strings, fragments, and encoded path components
        elif self.path.startswith("/redirect-with-query"):
            self.send_response(302)
            self.send_header("Location", f"{ext_target}/stolen-data?auth=token123#fragment")
            self.end_headers()

        # Page with client-side JavaScript redirect
        elif self.path == "/js-redirect-page":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(f"""<html><body>
                <script>window.location.href = "{ext_target}/js-leak";</script>
            </body></html>""".encode("utf-8"))

        # Page embedding external subresources (img, script, link, fetch)
        elif self.path == "/subresources-page":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(f"""<html><body>
                <img src="{ext_target}/img.png" alt="external-img" />
                <script src="{ext_target}/script.js"></script>
                <link rel="stylesheet" href="{ext_target}/style.css" />
                <script>fetch("{ext_target}/api-call").catch(() => {{}});</script>
            </body></html>""".encode("utf-8"))

        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def network_test_servers():
    InstrumentedDestHandler.requests_received = []

    s_dest = http.server.HTTPServer(("127.0.0.1", 0), InstrumentedDestHandler)
    port_dest = s_dest.server_port
    t_dest = threading.Thread(target=s_dest.serve_forever, daemon=True)
    t_dest.start()

    OriginServerHandler.dest_port = port_dest
    s_orig = http.server.HTTPServer(("127.0.0.1", 0), OriginServerHandler)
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


class TestRedirectAndOutboundNetworkEnforcement:
    """Area 4: Verify same-origin redirect chains succeed and all cross-origin attempts are blocked."""

    def test_same_origin_302_and_307_and_multihop_chains(self, network_test_servers, tmp_path):
        """Same-origin 302, 307, and multi-hop redirect chains succeed cleanly."""
        from playwright.sync_api import sync_playwright

        origin_url = network_test_servers["origin_url"]
        req = RunRequest(url=origin_url, allow_mutations=False)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path, step_timeout_ms=4000)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)

            # 302 redirect
            tc_302 = TestCase(
                id="TC-SO-302",
                title="Same-Origin 302",
                category="navigation",
                actions=[
                    FunctionalAction(action="navigate", selector=f"{origin_url}/same-origin-302"),
                    FunctionalAction(action="assert_text", selector="h1", expected="Landing Page"),
                ],
            )
            executor.execute_suite([tc_302], browser=browser)
            assert tc_302.status == "passed"

            # 307 redirect
            tc_307 = TestCase(
                id="TC-SO-307",
                title="Same-Origin 307",
                category="navigation",
                actions=[
                    FunctionalAction(action="navigate", selector=f"{origin_url}/same-origin-307"),
                    FunctionalAction(action="assert_text", selector="h1", expected="Landing Page"),
                ],
            )
            executor.execute_suite([tc_307], browser=browser)
            assert tc_307.status == "passed"

            # Multi-hop same-origin chain
            tc_chain = TestCase(
                id="TC-SO-CHAIN",
                title="Same-Origin Multi-hop",
                category="navigation",
                actions=[
                    FunctionalAction(action="navigate", selector=f"{origin_url}/chain-hop-1"),
                    FunctionalAction(action="assert_text", selector="h1", expected="Landing Page"),
                ],
            )
            executor.execute_suite([tc_chain], browser=browser)
            assert tc_chain.status == "passed"

            browser.close()

    def test_cross_origin_redirect_destinations_receive_zero_requests(self, network_test_servers, tmp_path):
        """Cross-origin redirects (302, 307, mixed chain, query/hash) blocked with ZERO requests received."""
        from playwright.sync_api import sync_playwright

        origin_url = network_test_servers["origin_url"]
        InstrumentedDestHandler.requests_received.clear()

        req = RunRequest(url=origin_url, allow_mutations=True)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path, step_timeout_ms=4000)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)

            scenarios = [
                ("TC-XO-302", f"{origin_url}/cross-origin-302"),
                ("TC-XO-307", f"{origin_url}/cross-origin-307"),
                ("TC-XO-CHAIN", f"{origin_url}/chain-mixed-1"),
                ("TC-XO-QUERY", f"{origin_url}/redirect-with-query"),
            ]

            for tc_id, url in scenarios:
                tc = TestCase(
                    id=tc_id,
                    title="Cross-Origin Redirect Attempt",
                    category="navigation",
                    actions=[FunctionalAction(action="navigate", selector=url)],
                )
                executor.execute_suite([tc], browser=browser)
                assert tc.status == "blocked", f"Scenario {tc_id} must be marked blocked"

            browser.close()

        # Strict proof: The destination server received EXACTLY ZERO requests
        assert len(InstrumentedDestHandler.requests_received) == 0, (
            f"Cross-origin destination was contacted! Requests: {InstrumentedDestHandler.requests_received}"
        )

    def test_client_side_js_redirect_and_subresources_blocked(self, network_test_servers, tmp_path):
        """Client-side window.location and external subresources (img, script, link, fetch) are blocked."""
        from playwright.sync_api import sync_playwright

        origin_url = network_test_servers["origin_url"]
        InstrumentedDestHandler.requests_received.clear()

        req = RunRequest(url=origin_url, allow_mutations=False)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path, step_timeout_ms=4000)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)

            # Client-side JavaScript redirect
            tc_js = TestCase(
                id="TC-JS-REDIRECT",
                title="Client-Side JS Redirect",
                category="navigation",
                actions=[FunctionalAction(action="navigate", selector=f"{origin_url}/js-redirect-page")],
            )
            executor.execute_suite([tc_js], browser=browser)

            # External subresources on page
            tc_sub = TestCase(
                id="TC-SUBRESOURCES",
                title="External Subresources",
                category="navigation",
                actions=[FunctionalAction(action="navigate", selector=f"{origin_url}/subresources-page")],
            )
            executor.execute_suite([tc_sub], browser=browser)

            browser.close()

        # Verify destination received zero requests for JS redirect or subresources
        assert len(InstrumentedDestHandler.requests_received) == 0, (
            f"External subresources contacted destination! Requests: {InstrumentedDestHandler.requests_received}"
        )


# ===========================================================================
# 5. Coverage and Reporting Invariants
# ===========================================================================

class TestCoverageAndReportingInvariants:
    """Area 5: Verify mathematical invariants and report consistency."""

    def test_coverage_mathematical_invariants(self, tmp_path):
        """Verify:
        - discovered_transitions == verified + failed + blocked + untested
        - attempted_transitions == verified + failed
        - 0 <= visited_pages <= discovered_pages
        - 0 <= exercised_elements <= observed_elements
        - blocked transitions never become verified solely because intermediate page was visited.
        """
        base_url = "http://127.0.0.1:8000"
        p1 = PageSnapshot(url=f"{base_url}/", title="Home", links=[f"{base_url}/cart", f"{base_url}/checkout"])
        p2 = PageSnapshot(url=f"{base_url}/cart", title="Cart", links=[f"{base_url}/checkout"])
        p3 = PageSnapshot(url=f"{base_url}/checkout", title="Checkout")

        # Passing test
        tc_pass = TestCase(
            id="TC-PASS",
            title="Pass Test",
            category="cart",
            actions=[
                FunctionalAction(action="navigate", selector=f"{base_url}/cart"),
                FunctionalAction(action="assert_text", selector="h1", expected="Cart"),
            ],
            assertion_results=[AssertionResult(name="check_cart", assertion_type="assert_text", expected="Cart", actual="Cart", passed=True)],
        )
        tc_pass.mark_passed("Cart verified")
        tc_pass.step_results = [
            StepResult(step_number=1, description="nav", action="navigate", expected_state="ok", actual_state="ok", status="passed"),
            StepResult(step_number=2, description="assert", action="assert_text", expected_state="ok", actual_state="ok", status="passed"),
        ]

        # Blocked test attempting payment on checkout
        tc_blocked = TestCase(
            id="TC-BLOCKED",
            title="Blocked Test",
            category="payment",
            actions=[
                FunctionalAction(action="navigate", selector=f"{base_url}/checkout"),
                FunctionalAction(action="click", selector="#payNow"),
            ],
        )
        tc_blocked.mark_blocked("Payment blocked")
        tc_blocked.step_results = [
            StepResult(step_number=1, description="nav", action="navigate", expected_state="ok", actual_state="Blocked", status="blocked"),
        ]

        nodes, edges = build_interaction_graph([p1, p2, p3], [tc_pass, tc_blocked], base_url=base_url)
        metrics = calculate_coverage_metrics(nodes, edges, [tc_pass, tc_blocked])

        disc = metrics["discovered_transitions"]
        ver = metrics["verified_transitions"]
        failed = metrics["failed_transitions"]
        blocked = metrics["blocked_transitions"]
        untested = metrics["untested_transitions"]
        attempted = metrics["attempted_transitions"]

        # Invariant 1: total discovered = verified + failed + blocked + untested
        assert disc == ver + failed + blocked + untested, f"Invariant violated: {disc} != {ver} + {failed} + {blocked} + {untested}"

        # Invariant 2: attempted = verified + failed
        assert attempted == ver + failed, f"Invariant violated: {attempted} != {ver} + {failed}"

        # Invariant 3: page limits
        assert 0 <= metrics["visited_pages"] <= metrics["discovered_pages"]

        # Invariant 4: element limits
        assert 0 <= metrics["exercised_interactive_elements"] <= metrics["observed_interactive_elements"]

        # Invariant 5: Blocked test transition never counted as verified
        edge_checkout = next((e for e in edges.values() if "checkout" in e.target and "payNow" in e.id), None)
        if edge_checkout:
            assert edge_checkout.status != "verified"

    def test_report_consistency_across_formats(self, tmp_path):
        """Verify JSON, CSV, and HTML reports agree on test statuses, counts, and invariants."""
        req = RunRequest(url="http://127.0.0.1:8000")
        out_dir = tmp_path / "reports"
        out_dir.mkdir()

        tc_pass = TestCase(id="FUNC-P", title="Pass", status="passed")
        tc_fail = TestCase(id="FUNC-F", title="Fail", status="failed", failure_reason="Assertion failed")
        tc_block = TestCase(id="FUNC-B", title="Block", status="blocked", failure_reason="Blocked by policy")

        tests = [tc_pass, tc_fail, tc_block]
        metrics = compute_functional_metrics(tests)

        assert metrics["total"] == 3
        assert metrics["passed"] == 1
        assert metrics["failed"] == 1
        assert metrics["blocked"] == 1

        run_result = RunResult(
            request=req,
            run_id="run_safety_consistency",
            status="completed",
            output_dir=str(out_dir),
            test_cases=tests,
        )

        report_dir = write_reports(run_result)

        # 1. JSON report
        json_path = report_dir / "report.json"
        assert json_path.exists()
        with open(json_path, "r", encoding="utf-8") as f:
            jdata = json.load(f)
        tc_json = jdata.get("test_cases", [])
        assert len(tc_json) == 3
        assert any(t["id"] == "FUNC-B" and t["status"] == "blocked" for t in tc_json)
        assert any(t["id"] == "FUNC-P" and t["status"] == "passed" for t in tc_json)
        assert any(t["id"] == "FUNC-F" and t["status"] == "failed" for t in tc_json)

        # 2. CSV report
        csv_path = report_dir / "functional_tests.csv"
        if not csv_path.exists():
            csv_path = report_dir / "test_cases.csv"
        assert csv_path.exists()
        with open(csv_path, "r", encoding="utf-8") as f:
            csv_content = f.read()
        assert "FUNC-B" in csv_content
        assert "blocked" in csv_content

        # 3. HTML report
        html_path = report_dir / "report.html"
        assert html_path.exists()
        with open(html_path, "r", encoding="utf-8") as f:
            html_content = f.read()
        assert "Blocked" in html_content
        assert "FUNC-B" in html_content
