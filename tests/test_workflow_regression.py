"""Phase 7: Regression validation tests for multi-step workflows, shopping cart, form workflows,
test isolation, safety restrictions, step-by-step reporting, and AI discovery.
"""
from __future__ import annotations

import http.server
import json
import socket
import tempfile
import threading
from pathlib import Path
from unittest.mock import MagicMock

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
from qa_agent.exports.reporting import evaluate_test_cases, write_reports
from qa_agent.logic.functional_planner import (
    FunctionalPlanner,
    validate_functional_action,
    validate_functional_test_case,
)
from qa_agent.logic.reasoning import HeuristicReasoner
from qa_agent.logic.safety import is_local_target, is_workflow_mutation_authorized, safety_check


# ---------------------------------------------------------------------------
# HTML Mock Target simulating Shopping Cart, Forms, and State Transitions
# ---------------------------------------------------------------------------

_WORKFLOW_HTML = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Juice Shop Workflow Mock</title>
    <style>
        body { font-family: sans-serif; margin: 10px; }
        .hidden { display: none !important; }
        .cart-table { width: 100%; border-collapse: collapse; }
        .cart-table th, .cart-table td { border: 1px solid #ccc; padding: 6px; }
        .empty-cart { padding: 20px; background: #f9f9f9; text-align: center; }
    </style>
</head>
<body>
    <header>
        <h1>OWASP Juice Shop Mock</h1>
        <button id="cartBtn" aria-label="Show the shopping cart" onclick="showBasket()">
            <span class="warn-notification">0</span>
        </button>
    </header>

    <div id="catalogView">
        <h2>Products</h2>
        <div class="product-item" data-id="1">
            <span class="product-name">Apple Juice (1000ml)</span>
            <span class="product-price">1.99¤</span>
            <button class="add-to-basket" aria-label="Add to Basket" onclick="addToBasket('Apple Juice (1000ml)', 1.99)">Add to Basket</button>
        </div>
        <div class="product-item" data-id="2">
            <span class="product-name">Orange Juice (1000ml)</span>
            <span class="product-price">2.99¤</span>
            <button class="add-to-basket" aria-label="Add to Basket" onclick="addToBasket('Orange Juice (1000ml)', 2.99)">Add to Basket</button>
        </div>
    </div>

    <div id="basketView" class="hidden">
        <h2>Shopping Basket</h2>
        <div id="emptyBasketMessage" class="empty-cart">Your basket is empty!</div>
        <div id="basketTableContainer" class="hidden">
            <table class="cart-table">
                <thead><tr><th>Product</th><th>Price</th><th>Quantity</th><th>Total</th><th>Action</th></tr></thead>
                <tbody id="basketBody"></tbody>
            </table>
        </div>
        <div id="price">Total Price: 0.00¤</div>
    </div>

    <div id="contactView">
        <h2>Customer Feedback</h2>
        <form id="feedbackForm" onsubmit="event.preventDefault(); submitFeedback();">
            <input type="text" id="feedbackComment" placeholder="Comment" />
            <span id="feedbackRating">
                <button type="button" class="rating-star" onclick="setRating(4)">4 Stars</button>
            </span>
            <code id="captcha">7+3*2</code>
            <input type="text" id="feedbackCaptcha" placeholder="Captcha" />
            <button type="submit" id="feedbackSubmit" disabled>Submit</button>
        </form>
        <div id="feedbackConfirmation" class="hidden">Thank you for your feedback!</div>
    </div>

    <script>
        let cart = [];
        let rating = 0;

        function updateCartBadge() {
            const count = cart.reduce((sum, item) => sum + item.qty, 0);
            document.querySelector('.warn-notification').textContent = count;
        }

        function addToBasket(name, price) {
            const existing = cart.find(i => i.name === name);
            if (existing) {
                existing.qty += 1;
            } else {
                cart.push({ name: name, price: price, qty: 1 });
            }
            updateCartBadge();
            renderBasket();
        }

        function showBasket() {
            document.getElementById('catalogView').classList.add('hidden');
            document.getElementById('basketView').classList.remove('hidden');
            renderBasket();
        }

        function renderBasket() {
            const tbody = document.getElementById('basketBody');
            const emptyMsg = document.getElementById('emptyBasketMessage');
            const tableCont = document.getElementById('basketTableContainer');
            const priceEl = document.getElementById('price');

            if (cart.length === 0) {
                emptyMsg.classList.remove('hidden');
                tableCont.classList.add('hidden');
                priceEl.textContent = 'Total Price: 0.00¤';
                return;
            }

            emptyMsg.classList.add('hidden');
            tableCont.classList.remove('hidden');
            tbody.innerHTML = '';
            let total = 0;

            cart.forEach((item, idx) => {
                const itemTotal = item.price * item.qty;
                total += itemTotal;
                const tr = document.createElement('tr');
                tr.innerHTML = `
                    <td class="cdk-column-product">${item.name}</td>
                    <td class="cdk-column-price">${item.price.toFixed(2)}¤</td>
                    <td class="cdk-column-quantity">
                        <button class="dec-qty" onclick="changeQty(${idx}, -1)">-</button>
                        <span class="cell-initial-font">${item.qty}</span>
                        <button class="inc-qty" onclick="changeQty(${idx}, 1)">+</button>
                    </td>
                    <td>${itemTotal.toFixed(2)}¤</td>
                    <td class="cdk-column-remove">
                        <button class="remove-item" onclick="removeItem(${idx})">Delete</button>
                    </td>
                `;
                tbody.appendChild(tr);
            });

            priceEl.textContent = 'Total Price: ' + total.toFixed(2) + '¤';
        }

        function changeQty(index, delta) {
            if (cart[index]) {
                cart[index].qty += delta;
                if (cart[index].qty <= 0) {
                    cart.splice(index, 1);
                }
            }
            updateCartBadge();
            renderBasket();
        }

        function removeItem(index) {
            cart.splice(index, 1);
            updateCartBadge();
            renderBasket();
        }

        function setRating(val) {
            rating = val;
            checkFormValidity();
        }

        function checkFormValidity() {
            const comment = document.getElementById('feedbackComment').value.trim();
            const captcha = document.getElementById('feedbackCaptcha').value.trim();
            document.getElementById('feedbackSubmit').disabled = !(comment && rating > 0 && captcha);
        }

        document.getElementById('feedbackComment').addEventListener('input', checkFormValidity);
        document.getElementById('feedbackCaptcha').addEventListener('input', checkFormValidity);

        function submitFeedback() {
            document.getElementById('feedbackComment').value = '';
            document.getElementById('feedbackCaptcha').value = '';
            rating = 0;
            document.getElementById('feedbackSubmit').disabled = true;
            document.getElementById('feedbackConfirmation').classList.remove('hidden');
        }
    </script>
</body>
</html>"""


class _WorkflowServer(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        body = _WORKFLOW_HTML.encode("utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def workflow_web_server():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    server = http.server.HTTPServer(("127.0.0.1", port), _WorkflowServer)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


# ---------------------------------------------------------------------------
# Tests for Phase 1 & Phase 2: Shopping Cart Lifecycle & State Consistency
# ---------------------------------------------------------------------------

class TestShoppingCartWorkflow:
    def test_complete_shopping_cart_lifecycle(self, workflow_web_server, tmp_path):
        """Phase 1: Catalog -> record name/price -> add to basket -> verify count -> verify basket -> remove -> empty state."""
        req = RunRequest(url=workflow_web_server)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path / "evidence")

        cart_test = TestCase(
            id="FUNC-PROD-002",
            title="Complete Shopping Cart Lifecycle",
            category="shopping_cart",
            actions=[
                FunctionalAction(action="navigate", selector=workflow_web_server, description="Open catalog"),
                FunctionalAction(action="assert_visible", selector=".product-item", description="Verify products"),
                FunctionalAction(action="record_text", selector=".product-item .product-name", value="product_name", description="Record name"),
                FunctionalAction(action="record_text", selector=".product-item .product-price", value="product_price", description="Record price"),
                FunctionalAction(action="assert_text", selector=".warn-notification", expected="0", description="Initial cart empty"),
                FunctionalAction(action="click", selector=".product-item button.add-to-basket", description="Add item"),
                FunctionalAction(action="assert_text", selector=".warn-notification", expected="1", description="Verify cart count 1"),
                FunctionalAction(action="click", selector="#cartBtn", description="Open basket"),
                FunctionalAction(action="assert_visible", selector="#basketTableContainer", description="Basket visible"),
                FunctionalAction(action="assert_text", selector=".cdk-column-product", expected="{product_name}", description="Product in basket"),
                FunctionalAction(action="assert_text", selector=".cdk-column-quantity .cell-initial-font", expected="1", description="Quantity 1"),
                FunctionalAction(action="assert_text", selector=".cdk-column-price", expected="{product_price}", description="Price matches"),
                FunctionalAction(action="click", selector="button.remove-item", description="Remove item"),
                FunctionalAction(action="assert_visible", selector="#emptyBasketMessage", description="Empty basket message"),
                FunctionalAction(action="assert_text", selector="#price", expected="0.00", description="Total price 0"),
            ],
            expected="Complete shopping cart workflow succeeds with state verification",
        )

        executor.execute_suite([cart_test])
        assert cart_test.status == "passed"
        assert len(cart_test.step_results) == 15
        assert all(sr.status == "passed" for sr in cart_test.step_results)
        assert all(ar.passed for ar in cart_test.assertion_results)

    def test_failed_cart_workflow_captures_failure_reason_and_evidence(self, workflow_web_server, tmp_path):
        """Failed assertion in workflow halts steps, records failure reason and evidence."""
        req = RunRequest(url=workflow_web_server)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path / "evidence")

        fail_test = TestCase(
            id="FUNC-PROD-FAIL-001",
            title="Failed Cart Workflow Verification",
            category="shopping_cart",
            actions=[
                FunctionalAction(action="navigate", selector=workflow_web_server),
                FunctionalAction(action="click", selector=".product-item button.add-to-basket"),
                # Expecting cart count 99 will fail
                FunctionalAction(action="assert_text", selector=".warn-notification", expected="99"),
                FunctionalAction(action="click", selector="#cartBtn"),
            ],
            expected="Cart count equals 99",
        )

        executor.execute_suite([fail_test])
        assert fail_test.status == "failed"
        assert "99" in fail_test.failure_reason or "does not match" in fail_test.failure_reason
        assert len(fail_test.evidence) > 0
        # Subsequent steps should be halted
        assert len(fail_test.step_results) == 3
        assert fail_test.step_results[-1].status == "failed"

    def test_cart_quantity_increase_decrease_and_recalculation(self, workflow_web_server, tmp_path):
        """Phase 2: Test increasing/decreasing quantity and dynamic total recalculation."""
        req = RunRequest(url=workflow_web_server)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path / "evidence")

        qty_test = TestCase(
            id="FUNC-CART-002",
            title="Quantity & Total Calculation",
            category="shopping_cart",
            actions=[
                FunctionalAction(action="navigate", selector=workflow_web_server),
                FunctionalAction(action="click", selector=".product-item button.add-to-basket"),
                FunctionalAction(action="click", selector="#cartBtn"),
                FunctionalAction(action="assert_text", selector=".cdk-column-quantity .cell-initial-font", expected="1"),
                FunctionalAction(action="assert_text", selector="#price", expected="1.99"),
                # Increase quantity
                FunctionalAction(action="click", selector="button.inc-qty"),
                FunctionalAction(action="assert_text", selector=".cdk-column-quantity .cell-initial-font", expected="2"),
                FunctionalAction(action="assert_text", selector="#price", expected="3.98"),
                # Decrease quantity
                FunctionalAction(action="click", selector="button.dec-qty"),
                FunctionalAction(action="assert_text", selector=".cdk-column-quantity .cell-initial-font", expected="1"),
                FunctionalAction(action="assert_text", selector="#price", expected="1.99"),
            ],
            expected="Quantity adjusts and price recalculates accurately",
        )

        executor.execute_suite([qty_test])
        assert qty_test.status == "passed"
        assert all(ar.passed for ar in qty_test.assertion_results)


# ---------------------------------------------------------------------------
# Tests for Phase 3: Form Submission Workflows
# ---------------------------------------------------------------------------

class TestFormSubmissionWorkflows:
    def test_feedback_form_validation_and_synthetic_submission(self, workflow_web_server, tmp_path):
        """Phase 3: Test missing fields disable submit, captcha calculation, submission, and idempotency."""
        req = RunRequest(url=workflow_web_server)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path / "evidence")

        form_test = TestCase(
            id="FUNC-FORM-002",
            title="Feedback Submission & Idempotency",
            category="forms",
            actions=[
                FunctionalAction(action="navigate", selector=workflow_web_server),
                # Submit button initially disabled
                FunctionalAction(action="assert_attribute", selector="#feedbackSubmit", attribute_name="disabled", expected="true"),
                # Fill comment
                FunctionalAction(action="fill", selector="#feedbackComment", value="Automated test feedback"),
                # Select rating
                FunctionalAction(action="click", selector=".rating-star"),
                # Solve captcha 7+3*2 = 13
                FunctionalAction(action="solve_captcha", selector="#captcha", value="#feedbackCaptcha"),
                # Submit should now be enabled
                FunctionalAction(action="click", selector="#feedbackSubmit"),
                # Verify confirmation
                FunctionalAction(action="assert_visible", selector="#feedbackConfirmation"),
                # Verify duplicate submit prevented (button disabled again)
                FunctionalAction(action="assert_attribute", selector="#feedbackSubmit", attribute_name="disabled", expected="true"),
            ],
            expected="Form validates inputs, submits synthetically, and prevents duplicate submissions",
        )

        executor.execute_suite([form_test])
        assert form_test.status == "passed"
        assert all(ar.passed for ar in form_test.assertion_results)


# ---------------------------------------------------------------------------
# Tests for Phase 4: AI Workflow Discovery
# ---------------------------------------------------------------------------

class TestWorkflowDiscovery:
    def test_heuristic_reasoner_discovers_multi_step_workflows(self):
        """Phase 4: Heuristic planner generates multi-step workflows with structured validation."""
        reasoner = HeuristicReasoner()
        pages = [
            PageSnapshot(url="http://localhost:3001/#/", title="Juice Shop Catalog", forms=1, buttons=5),
            PageSnapshot(url="http://localhost:3001/#/search", title="Search", forms=1, buttons=3),
            PageSnapshot(url="http://localhost:3001/#/basket", title="Basket", forms=0, buttons=2),
            PageSnapshot(url="http://localhost:3001/#/login", title="Login", forms=1, buttons=2),
            PageSnapshot(url="http://localhost:3001/#/contact", title="Contact", forms=1, buttons=1),
        ]
        req = RunRequest(url="http://localhost:3001/#/")
        workflows = reasoner.plan_functional(req, [], pages)
        workflow_ids = [w.id for w in workflows]

        assert "FUNC-FLOW-001" in workflow_ids  # Search, select, add, verify
        assert "FUNC-FLOW-002" in workflow_ids  # Login invalid credentials rejection
        assert "FUNC-FLOW-003" in workflow_ids  # Form input validation feedback
        assert "FUNC-FLOW-004" in workflow_ids  # Basket item addition and clean removal

        # Check structure of FUNC-FLOW-001
        flow_001 = next(w for w in workflows if w.id == "FUNC-FLOW-001")
        assert len(flow_001.actions) >= 5
        assert any(a.action == "assert_text" for a in flow_001.actions)

    def test_planner_integrates_discovered_workflows(self):
        req = RunRequest(url="http://localhost:3001/#/")
        pages = [
            PageSnapshot(url="http://localhost:3001/#/", title="Catalog", forms=1, buttons=5),
            PageSnapshot(url="http://localhost:3001/#/basket", title="Basket", forms=0, buttons=2),
        ]
        planner = FunctionalPlanner(req, pages=pages)
        tests = planner.plan()
        ids = [t.id for t in tests]

        # Built-in workflows
        assert "FUNC-PROD-002" in ids
        assert "FUNC-CART-002" in ids
        assert "FUNC-CART-003" in ids
        assert "FUNC-FORM-001" in ids
        assert "FUNC-FORM-002" in ids
        # Discovered workflows
        assert "FUNC-FLOW-001" in ids


# ---------------------------------------------------------------------------
# Tests for Phase 5: Safety Restrictions & Target Scoping
# ---------------------------------------------------------------------------

class TestSafetyAndIsolation:
    def test_local_target_scoping(self):
        """Authorizes non-destructive local mutations strictly on local loopback."""
        req_local = RunRequest(url="http://localhost:3001/#/")
        assert is_local_target("http://localhost:3001/#/") is True
        assert is_local_target("http://127.0.0.1:3000") is True
        assert is_local_target("https://juice-shop.herokuapp.com") is False
        assert is_local_target("https://production-target.com") is False

        # Mutation authorization for safe functional categories on local
        assert is_workflow_mutation_authorized(req_local, "http://localhost:3001/#/", "shopping_cart") is True
        assert is_workflow_mutation_authorized(req_local, "http://localhost:3001/#/", "forms") is True
        # Destructive or payment operations are NEVER authorized
        assert is_workflow_mutation_authorized(req_local, "http://localhost:3001/#/", "payment") is False
        assert is_workflow_mutation_authorized(req_local, "http://localhost:3001/#/", "checkout") is False

        # Production target is NEVER authorized without global allow_mutations
        req_prod = RunRequest(url="https://production-target.com", allow_mutations=False)
        assert is_workflow_mutation_authorized(req_prod, "https://production-target.com", "shopping_cart") is False

    def test_navigation_to_external_origin_blocked(self):
        from qa_agent.logic.functional_planner import validate_functional_action
        action = FunctionalAction(action="navigate", selector="https://external-malicious-site.com")
        is_safe = validate_functional_action(action, "http://localhost:3001/#/")
        assert is_safe is False


# ---------------------------------------------------------------------------
# Tests for Phase 6: Step Results and Evidence Reporting
# ---------------------------------------------------------------------------

class TestStepResultsReporting:
    def test_step_results_captured_and_rendered_in_reports(self, tmp_path):
        req = RunRequest(url="http://localhost:3001/#/")
        result = RunResult(request=req, run_id="run-step-report", output_dir=str(tmp_path))

        test = TestCase(
            id="FUNC-PROD-002",
            title="Complete Shopping Cart Workflow",
            category="shopping_cart",
            status="passed",
            duration_ms=450.0,
            step_results=[
                StepResult(1, "Open catalog", "navigate", "Page loaded", "Completed navigate successfully", "passed", 120.0),
                StepResult(2, "Add product", "click", "Element clicked", "Completed click successfully", "passed", 80.0),
                StepResult(3, "Verify cart count", "assert_text", "1", "1", "passed", 50.0),
            ],
            assertion_results=[
                AssertionResult("assert_text", "assert_text", "1", "1", True, "Count matches"),
            ],
        )
        result.test_cases = [test]

        out = write_reports(result)
        html_content = (out / "report.html").read_text(encoding="utf-8")
        report_json = json.loads((out / "report.json").read_text(encoding="utf-8"))

        # HTML includes step details
        assert "View 3 Steps &amp; States" in html_content
        assert "Open catalog" in html_content
        assert "Verify cart count" in html_content

        # JSON includes serialized step_results
        tc_json = report_json["test_cases"][0]
        assert len(tc_json["step_results"]) == 3
        assert tc_json["step_results"][2]["expected_state"] == "1"
        assert tc_json["step_results"][2]["actual_state"] == "1"


# ---------------------------------------------------------------------------
# Phase 1: CAPTCHA Evaluation Safety Tests
# ---------------------------------------------------------------------------

class TestCaptchaEvaluationSafety:
    def test_valid_arithmetic_expressions(self):
        from qa_agent.logic.safety import safe_eval_arithmetic
        assert safe_eval_arithmetic("3 + 5") == 8
        assert safe_eval_arithmetic("10 - 4") == 6
        assert safe_eval_arithmetic("2 * 3 + 4") == 10
        assert safe_eval_arithmetic("14 / 2") == 7.0
        assert safe_eval_arithmetic("15 // 4") == 3
        assert safe_eval_arithmetic("17 % 5") == 2
        assert safe_eval_arithmetic("-(2 + 3)") == -5
        assert safe_eval_arithmetic("+5 * (6 - 2)") == 20
        assert safe_eval_arithmetic(" ( 10 + 20 ) / 2 ") == 15.0

    def test_reject_function_calls_and_imports(self):
        from qa_agent.logic.safety import safe_eval_arithmetic
        assert safe_eval_arithmetic("__import__('os').system('dir')") is None
        assert safe_eval_arithmetic("eval('2+2')") is None
        assert safe_eval_arithmetic("exec('print(1)')") is None
        assert safe_eval_arithmetic("open('secret.txt')") is None
        assert safe_eval_arithmetic("print(42)") is None

    def test_reject_variables_and_attributes(self):
        from qa_agent.logic.safety import safe_eval_arithmetic
        assert safe_eval_arithmetic("x + 1") is None
        assert safe_eval_arithmetic("math.pi") is None
        assert safe_eval_arithmetic("().__class__") is None
        assert safe_eval_arithmetic("x.__doc__") is None

    def test_reject_comprehensions_and_non_numerics(self):
        from qa_agent.logic.safety import safe_eval_arithmetic
        assert safe_eval_arithmetic("[x for x in (1, 2)]") is None
        assert safe_eval_arithmetic("{1: 2}") is None
        assert safe_eval_arithmetic("'hello' + 'world'") is None
        assert safe_eval_arithmetic("True + 1") is None
        assert safe_eval_arithmetic("False") is None

    def test_reject_power_and_resource_exhaustion(self):
        from qa_agent.logic.safety import safe_eval_arithmetic
        # Exponentiation/Pow is rejected to prevent Denial of Service
        assert safe_eval_arithmetic("2 ** 1000000") is None
        assert safe_eval_arithmetic("2 ** 3") is None
        # Huge numbers exceeding max_val rejected
        assert safe_eval_arithmetic("2000000 + 1") is None
        # Excessively long expression rejected
        long_expr = " + ".join(["1"] * 200)
        assert safe_eval_arithmetic(long_expr) is None
        # Division by zero returns None safely without unhandled crash
        assert safe_eval_arithmetic("10 / 0") is None
        assert safe_eval_arithmetic("10 // 0") is None
        assert safe_eval_arithmetic("10 % 0") is None


# ---------------------------------------------------------------------------
# Phase 2: Target Hardening & Lookalike Protection Tests
# ---------------------------------------------------------------------------

class TestTargetHardening:
    def test_lookalike_hostnames_rejected(self):
        # Lookalike domains attempting to trick naive 'localhost' in url checks
        assert is_local_target("http://localhost.attacker.com") is False
        assert is_local_target("http://localhost.attacker.com:3000") is False
        assert is_local_target("http://127.0.0.1.nip.io") is False
        assert is_local_target("http://127.0.0.1.traefik.me:8080") is False
        assert is_local_target("http://attacker-localhost:3000") is False
        assert is_local_target("http://evil127.0.0.1") is False

    def test_valid_loopback_targets_accepted(self):
        assert is_local_target("http://localhost:3001/#/") is True
        assert is_local_target("http://localhost") is True
        assert is_local_target("http://127.0.0.1:3001/#/") is True
        assert is_local_target("http://127.0.0.2:8000") is True
        assert is_local_target("http://[::1]:3000/#/") is True

    def test_invalid_schemes_and_ports_rejected(self):
        assert is_local_target("javascript:alert(1)") is False
        assert is_local_target("file:///etc/passwd") is False
        assert is_local_target("data:text/html,<html>") is False
        assert is_local_target("http://localhost:70000") is False

    def test_dangerous_mutations_permanently_blocked(self):
        req = RunRequest(url="http://localhost:3001/#/", allow_mutations=True)
        # Payment and real purchase mutations are blocked even with allow_mutations=True
        assert is_workflow_mutation_authorized(req, req.url, "payment") is False
        assert is_workflow_mutation_authorized(req, req.url, "real_payment") is False
        assert is_workflow_mutation_authorized(req, req.url, "checkout_purchase") is False
        assert is_workflow_mutation_authorized(req, req.url, "external_notify") is False

    def test_credential_and_token_redaction(self):
        from qa_agent.core.redaction import redact_dict
        payload = {
            "token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.sensitive",
            "password": "SuperSecretPassword123!",
            "cookie": "connect.sid=s%3A123456789; Path=/",
            "authorization": "Bearer secret-token-xyz",
            "normal_field": "public_data",
        }
        redacted = redact_dict(payload)
        assert redacted["token"] == "[REDACTED]"
        assert redacted["password"] == "[REDACTED]"
        assert redacted["cookie"] == "[REDACTED]"
        assert redacted["authorization"] == "[REDACTED]"
        assert redacted["normal_field"] == "public_data"


# ---------------------------------------------------------------------------
# Phase 3 & 5: Cleanup Execution and AI Provenance Tests
# ---------------------------------------------------------------------------

class TestCleanupAndProvenance:
    def test_planner_provenance_separation(self):
        req = RunRequest(url="http://localhost:3001/#/")
        planner = FunctionalPlanner(req)
        cases = planner.plan()

        baseline_cases = [c for c in cases if c.id.startswith("FUNC-") and not c.id.startswith("FUNC-FLOW-")]
        heuristic_cases = [c for c in cases if c.id.startswith("FUNC-FLOW-")]

        # All baseline cases have provenance predefined
        for bc in baseline_cases:
            assert bc.provenance == "predefined", f"Case {bc.id} expected predefined provenance"

        # Discovered cases have provenance heuristic
        for hc in heuristic_cases:
            assert hc.provenance == "heuristic", f"Case {hc.id} expected heuristic provenance"

    def test_cart_cases_have_cleanup_actions(self):
        req = RunRequest(url="http://localhost:3001/#/")
        planner = FunctionalPlanner(req)
        cases = planner.plan()

        cart_cases = [c for c in cases if c.id in ("FUNC-PROD-002", "FUNC-CART-002", "FUNC-CART-003", "FUNC-FLOW-001", "FUNC-FLOW-004")]
        for cc in cart_cases:
            assert len(cc.cleanup_actions) > 0, f"Case {cc.id} must define cleanup actions"
            assert any(a.action == "navigate" and "basket" in (a.selector or "") for a in cc.cleanup_actions)


# ---------------------------------------------------------------------------
# Phase 6: Autonomous Discovery, Novelty, Deduplication & Safety Suite
# ---------------------------------------------------------------------------

class TestAutonomousDiscoveryAndSafetyRegression:
    def test_valid_ai_generated_plans(self):
        """A valid AI-generated plan with supported actions is validated, assigned provenance='ai_generated', and accepted."""
        req = RunRequest(url="http://localhost:3001/#/", application_name="Juice Shop")
        page = PageSnapshot(
            url="http://localhost:3001/#/",
            title="OWASP Juice Shop",
            interactive_elements=[
                {"tag": "button", "role": "button", "text": "Language Selection", "selector": "button[aria-label='Language selection menu']"},
                {"tag": "a", "role": "link", "text": "About Us", "selector": "a[href='#/about']"},
            ]
        )
        ai_case = TestCase(
            id="FUNC-AI-001",
            title="Language Selection Dialog Verification",
            category="ui",
            priority="medium",
            provenance="ai_generated",
            rationale="Verifies that the language selection menu opens and displays language options for accessibility.",
            source_observation="Observed button[aria-label='Language selection menu'] on http://localhost:3001/#/",
            steps=["Open language menu", "Verify dialog visibility"],
            actions=[
                FunctionalAction(action="navigate", selector="http://localhost:3001/#/"),
                FunctionalAction(action="click", selector="button[aria-label='Language selection menu']"),
                FunctionalAction(action="assert_visible", selector=".mat-menu-panel, [role='menu']"),
            ],
            expected="Language selection menu displays options.",
        )
        planner = FunctionalPlanner(req, [page])
        from unittest.mock import MagicMock
        mock_reasoner = MagicMock()
        mock_reasoner.plan_functional.return_value = [ai_case]
        planner._plan_with_ai = MagicMock(return_value=[ai_case])

        cases = planner.plan()
        discovered = [c for c in cases if c.id == "FUNC-AI-001"]
        assert len(discovered) == 1
        assert discovered[0].provenance == "ai_generated"
        assert discovered[0].rationale == "Verifies that the language selection menu opens and displays language options for accessibility."
        assert "Language selection menu" in discovered[0].source_observation

        telemetry = req.ai_metadata.get("discovery_telemetry", {})
        assert telemetry.get("candidate_count") == 1
        assert telemetry.get("accepted_count") == 1
        assert telemetry.get("rejected_count") == 0
        assert telemetry.get("deduplicated_count") == 0

    def test_malformed_provider_responses_fallback(self):
        """Malformed provider responses (non-JSON, missing keys, wrong types) are rejected and safely fall back to heuristic planning."""
        req = RunRequest(url="http://localhost:3001/#/")
        page = PageSnapshot(url="http://localhost:3001/#/", title="Test")
        planner = FunctionalPlanner(req, [page])

        # Return malformed test cases (missing title/actions, or not a TestCase)
        bad_case = TestCase(id="", title="")  # Invalid schema
        planner._plan_with_ai = MagicMock(return_value=[bad_case])

        cases = planner.plan()
        # Bad case was rejected
        assert not any(c.id == "" for c in cases)
        telemetry = req.ai_metadata.get("discovery_telemetry", {})
        assert telemetry.get("rejected_count") == 1
        assert telemetry.get("accepted_count") == 0

    def test_unsupported_actions_rejected(self):
        """Plans proposing unsupported actions (e.g. py_eval, drag_drop) are rejected by schema validation."""
        req = RunRequest(url="http://localhost:3001/#/")
        unsupported_case = TestCase(
            id="FUNC-AI-BAD-ACT",
            title="Dangerous Action Test",
            provenance="ai_generated",
            actions=[
                FunctionalAction(action="execute_shell", selector="rm -rf /"),
            ],
        )
        assert validate_functional_test_case(unsupported_case, req.url) is False

    def test_arbitrary_code_injection_attempts_rejected(self):
        """Plans attempting script injection or code evaluation in selectors or values are strictly rejected."""
        req = RunRequest(url="http://localhost:3001/#/")
        injections = [
            "<script>alert(1)</script>",
            "javascript:void(0)",
            "eval('dangerous()')",
            "exec('import os')",
            "document.cookie='leak'",
            "window.location='http://attacker.com'",
        ]
        for payload in injections:
            case = TestCase(
                id="FUNC-AI-XSS",
                title=f"Injection test {payload}",
                provenance="ai_generated",
                actions=[
                    FunctionalAction(action="fill", selector="#input", value=payload),
                ],
            )
            assert validate_functional_test_case(case, req.url) is False, f"Payload {payload} should have been rejected"

    def test_unsafe_navigation_blocked(self):
        """Navigation outside target origin or to cloud metadata endpoints is blocked."""
        req = RunRequest(url="http://localhost:3001/#/")
        unsafe_targets = [
            "http://attacker.com/steal",
            "http://evil-localhost:3001",
            "http://169.254.169.254/latest/meta-data/",
            "http://metadata.google.internal/computeMetadata/v1/",
        ]
        for target in unsafe_targets:
            act = FunctionalAction(action="navigate", selector=target)
            assert validate_functional_action(act, req.url) is False, f"Target {target} should be blocked"

    def test_dangerous_mutations_blocked(self):
        """Plans attempting dangerous mutations like checkout payment or real money transfer are blocked."""
        req = RunRequest(url="http://localhost:3001/#/", allow_mutations=False)
        dangerous_clicks = [
            FunctionalAction(action="click", selector="button#checkout-button"),
            FunctionalAction(action="click", selector="button[name='pay-button']"),
            FunctionalAction(action="click", selector="button.confirm-order"),
            FunctionalAction(action="click", selector="div.stripe-element"),
        ]
        for act in dangerous_clicks:
            assert validate_functional_action(act, req.url) is False, f"Action {act.selector} should be blocked"

        # Blocked category
        payment_case = TestCase(
            id="FUNC-AI-PAY",
            title="Direct Payment Processing",
            category="payment",
            provenance="ai_generated",
            actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/payment")],
        )
        assert is_workflow_mutation_authorized(req, req.url, payment_case.category) is False

    def test_provider_timeout_and_fallback(self):
        """When the AI provider times out or fails with an error, the reasoner safely falls back to heuristic planning."""
        from qa_agent.logic.reasoning import GoogleReasoner
        reasoner = GoogleReasoner(api_key="mock_invalid_key", model="gemini-3.8-flash")
        req = RunRequest(url="http://localhost:3001/#/")
        page = PageSnapshot(url="http://localhost:3001/#/", title="Test", interactive_elements=[{"tag": "button", "selector": "#btn"}])
        # Simulate network failure on _safe_request
        reasoner._safe_request = MagicMock(side_effect=TimeoutError("Request timed out after 30s"))

        cases = reasoner.plan_functional(req, baseline=[], pages=[page])
        # Safely falls back to heuristic tests without raising exception
        assert len(cases) > 0
        for c in cases:
            assert c.provenance == "heuristic"
        assert req.ai_metadata.get("fallback_used") is True

    def test_duplicate_workflow_detection(self):
        """Generated workflows with identical action sequences to baseline tests are deduplicated."""
        req = RunRequest(url="http://localhost:3001/#/")
        planner = FunctionalPlanner(req)
        baseline = planner._generate_baseline_suite()

        # Create a candidate that duplicates FUNC-AVAIL-002
        avail_002 = next(c for c in baseline if c.id == "FUNC-AVAIL-002")
        dup_candidate = TestCase(
            id="FUNC-AI-DUP",
            title="Duplicate Main View Check",
            provenance="ai_generated",
            actions=list(avail_002.actions),
            expected=avail_002.expected,
        )

        planner._plan_with_ai = MagicMock(return_value=[dup_candidate])
        cases = planner.plan()

        # The duplicate candidate was deduplicated
        assert not any(c.id == "FUNC-AI-DUP" for c in cases)
        telemetry = req.ai_metadata.get("discovery_telemetry", {})
        assert telemetry.get("deduplicated_count") == 1

    def test_provenance_labels_never_confused(self):
        """Provenance must be strictly separated: predefined for baseline, heuristic for deterministic fallback, ai_generated for genuine AI."""
        req = RunRequest(url="http://localhost:3001/#/")
        planner = FunctionalPlanner(req)
        cases = planner.plan()

        for c in cases:
            if c.id.startswith("FUNC-FLOW-"):
                assert c.provenance == "heuristic"
            elif c.id.startswith("FUNC-AI-"):
                assert c.provenance == "ai_generated"
            else:
                assert c.provenance == "predefined"


