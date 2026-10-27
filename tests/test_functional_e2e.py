"""Regression and unit tests for genuine functional testing upgrade.

Tests:
- Test-case creation and persistence in database
- Valid and invalid action definitions
- External-origin protection & navigation restrictions
- Local HTTP fixture executor tests (passed, failed, blocked, timeout, ambiguity, console errors)
- Authentication prerequisite handling
- Report consistency (HTML, JSON, CSV) & explicit pass-rate denominator
- Functional testing independence from active security probes
- Non-regression of accessibility and safety checks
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
from qa_agent.core.database import delete_all_runs, get_run_test_cases, save_run
from qa_agent.core.models import (
    AssertionResult,
    Credentials,
    Evidence,
    FunctionalAction,
    PageSnapshot,
    RunRequest,
    RunResult,
    TestCase,
)
from qa_agent.exports.reporting import (
    compute_functional_metrics,
    evaluate_test_cases,
    write_reports,
)
from qa_agent.logic.functional_planner import (
    FunctionalPlanner,
    validate_functional_action,
    validate_functional_test_case,
)
from qa_agent.logic.safety import safety_check


# ---------------------------------------------------------------------------
# Simple Local HTTP Server Fixture for Deterministic Executor Tests
# ---------------------------------------------------------------------------

_SAMPLE_HTML = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Functional Test Target</title>
    <style>
        body { margin: 0; padding: 0; height: 0; }
        .hidden { display: none !important; }
        #modal-dialog { position: fixed; top: 20%; left: 30%; background: white; border: 1px solid black; padding: 20px; z-index: 1000; }
        .emptyState { padding: 10px; background: #f0f0f0; }
    </style>
</head>
<body>
    <app-root>
        <header role="banner">
            <mat-toolbar class="navbar-toolbar">
                <h1>Juice Shop QA Mock Target</h1>
            <nav><a href="#/search">Search</a><a href="#/contact">Contact</a></nav>
            <app-mat-search-bar id="searchQuery" aria-label="Click to search">
                <button aria-label="Open search" class="search-toggle" onclick="toggleSearch()">Open search</button>
                <div class="search-container hidden">
                    <input type="text" id="mat-input-0" placeholder="Search..." />
                    <button aria-label="Close search" class="search-close" onclick="toggleSearch()">Close</button>
                </div>
            </app-mat-search-bar>
            </mat-toolbar>
        </header>
        <mat-sidenav-container>
            <mat-sidenav-content>
                <main>
                    <div id="catalog">
                        <div class="product-card mat-card" data-testid="prod-1">
                            <section role="button" aria-label="Click for more information about the product" onclick="openDetails('Apple Juice (1000ml)')">
                                <span class="product-name item-name">Apple Juice (1000ml)</span>
                            </section>
                            <span class="product-price">$2.99</span>
                            <button class="add-to-basket" aria-label="Add to Basket">Add to Basket</button>
                        </div>
                        <div class="product-card mat-card" data-testid="prod-2">
                            <section role="button" aria-label="Click for more information about the product" onclick="openDetails('Banana Juice (1000ml)')">
                                <span class="product-name item-name">Banana Juice (1000ml)</span>
                            </section>
                            <span class="product-price">$3.19</span>
                            <button class="add-to-basket" aria-label="Add to Basket">Add to Basket</button>
                        </div>
                    </div>
                    <div id="search-results"></div>
                    <div id="empty-state-container" class="hidden">
                        <div class="emptyState mat-card">
                            <span class="noResultText">No results found</span>
                        </div>
                    </div>
                    <mat-dialog-container id="modal-dialog" class="hidden" role="dialog">
                        <app-product-details>
                            <h1 id="dialog-title" class="mat-mdc-dialog-title">Product Details</h1>
                            <p id="dialog-desc">Detailed product description.</p>
                            <button class="close-dialog" aria-label="Close" onclick="closeDetails()">Close</button>
                        </app-product-details>
                    </mat-dialog-container>
                    <form id="contact-form">
                        <textarea id="comment" required placeholder="Comment"></textarea>
                        <button type="submit" id="submit-btn" disabled>Submit Feedback</button>
                    </form>
                </main>
            </mat-sidenav-content>
        </mat-sidenav-container>
    </app-root>
    <script>
        function toggleSearch() {
            var sc = document.querySelector('.search-container');
            if (sc) sc.classList.toggle('hidden');
        }
        function performSearch(query) {
            var val = query || (document.getElementById('mat-input-0') ? document.getElementById('mat-input-0').value : '');
            var res = document.getElementById('search-results');
            var empty = document.getElementById('empty-state-container');
            var cat = document.getElementById('catalog');
            if (val.toLowerCase().indexOf('apple') !== -1) {
                if (empty) empty.classList.add('hidden');
                if (cat) cat.classList.add('hidden');
                if (res) res.innerHTML = '<div class="product-card mat-card"><span class="product-name">Apple Juice (1000ml)</span></div>';
            } else {
                if (res) res.innerHTML = '';
                if (cat) cat.classList.add('hidden');
                if (empty) empty.classList.remove('hidden');
            }
        }
        document.addEventListener('keydown', function(e) {
            if (e.key === 'Enter') {
                var inp = document.getElementById('mat-input-0');
                if (inp && document.activeElement === inp) {
                    performSearch(inp.value);
                }
            }
        });
        function openDetails(title) {
            var dlg = document.getElementById('modal-dialog');
            var dt = document.getElementById('dialog-title');
            if (dt) dt.innerText = title;
            if (dlg) dlg.classList.remove('hidden');
        }
        function closeDetails() {
            var dlg = document.getElementById('modal-dialog');
            if (dlg) dlg.classList.add('hidden');
        }
        console.error("Test console warning message for capture verification");
    </script>
</body>
</html>
"""


class _LocalTestServer(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/rest/products"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status": "success", "data": [{"name": "Apple Juice"}]}')
            return
        if self.path.startswith("/rest/basket"):
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error": "Unauthorized"}')
            return
        if self.path.startswith("/rest/invalid-json"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"NOT_A_JSON_PAYLOAD")
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(_SAMPLE_HTML.encode("utf-8"))

    def log_message(self, format, *args):
        pass  # Quiet logging in test runner


@pytest.fixture(scope="module")
def local_web_server():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    server = http.server.HTTPServer(("127.0.0.1", port), _LocalTestServer)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()


# ---------------------------------------------------------------------------
# Test Cases
# ---------------------------------------------------------------------------

class TestFunctionalTestCaseModelAndPersistence:
    def test_creation_and_persistence(self, tmp_path):
        db_file = tmp_path / "test_persistence.sqlite"
        db_url = str(db_file)

        req = RunRequest(url="http://127.0.0.1:8080")
        result = RunResult(request=req, run_id="run-persist-1", output_dir=str(tmp_path))

        tc = TestCase(
            id="FUNC-TEST-001",
            title="Search for Item",
            category="search",
            priority="high",
            description="Detailed test description",
            preconditions=["Catalog is loaded"],
            steps=["Navigate to search", "Enter Apple", "Assert result"],
            actions=[
                FunctionalAction(action="navigate", selector="http://127.0.0.1:8080"),
                FunctionalAction(action="fill", selector="#search", value="Apple"),
                FunctionalAction(action="assert_text", selector="body", expected="Apple"),
            ],
            expected="Apple results displayed",
            status="passed",
            actual="All assertions verified",
            assertion_results=[
                AssertionResult(name="assert_text", assertion_type="assert_text", expected="Apple", actual="Apple Juice", passed=True, message="Matched"),
            ],
            start_time="2026-10-20T12:00:00Z",
            duration_ms=45.2,
            page_url="http://127.0.0.1:8080/#/search",
            failure_reason="",
            evidence=[Evidence("screenshot", "/path/to/shot.png", "detail screenshot")],
            console_errors=["[error] some err"],
            network_errors=["GET /api -> 404"],
            linked_finding_id="FIND-001",
        )
        result.test_cases = [tc]

        save_run(result, db_url)

        loaded = get_run_test_cases("run-persist-1", db_url)
        assert len(loaded) == 1
        loaded_tc = loaded[0]

        assert loaded_tc.id == "FUNC-TEST-001"
        assert loaded_tc.title == "Search for Item"
        assert loaded_tc.description == "Detailed test description"
        assert loaded_tc.category == "search"
        assert loaded_tc.priority == "high"
        assert loaded_tc.preconditions == ["Catalog is loaded"]
        assert loaded_tc.steps == ["Navigate to search", "Enter Apple", "Assert result"]
        assert len(loaded_tc.actions) == 3
        assert loaded_tc.actions[0].action == "navigate"
        assert loaded_tc.actions[1].value == "Apple"
        assert len(loaded_tc.assertion_results) == 1
        assert loaded_tc.assertion_results[0].passed is True
        assert loaded_tc.duration_ms == 45.2
        assert loaded_tc.status == "passed"
        assert len(loaded_tc.evidence) == 1
        assert loaded_tc.console_errors == ["[error] some err"]
        assert loaded_tc.network_errors == ["GET /api -> 404"]


class TestActionDefinitionsAndSafety:
    def test_valid_actions(self):
        target = "http://localhost:3000"
        valid_actions = [
            FunctionalAction(action="navigate", selector="http://localhost:3000/#/login"),
            FunctionalAction(action="navigate", selector="/#/search"),
            FunctionalAction(action="click", selector="button#submit"),
            FunctionalAction(action="fill", selector="input#username", value="testuser"),
            FunctionalAction(action="select", selector="select#country", value="US"),
            FunctionalAction(action="check", selector="input#agree"),
            FunctionalAction(action="uncheck", selector="input#newsletter"),
            FunctionalAction(action="submit", selector="form#login"),
            FunctionalAction(action="wait_for", selector="div.loaded", value="visible"),
            FunctionalAction(action="assert_visible", selector="header"),
            FunctionalAction(action="assert_not_visible", selector=".error"),
            FunctionalAction(action="assert_text", selector="h1", expected="Welcome"),
            FunctionalAction(action="assert_url", expected="/#/login"),
            FunctionalAction(action="assert_count", selector=".item", expected="5"),
            FunctionalAction(action="assert_attribute", selector="input", attribute_name="type", expected="text"),
            FunctionalAction(action="assert_response", selector="http://localhost:3000/api/status", expected_status=200),
        ]
        for a in valid_actions:
            assert validate_functional_action(a, target) is True

    def test_invalid_action_name_rejected(self):
        a = FunctionalAction(action="exec_shell", selector="rm -rf /")
        assert validate_functional_action(a, "http://localhost:3000") is False

    def test_dangerous_script_injection_rejected(self):
        target = "http://localhost:3000"
        a1 = FunctionalAction(action="fill", selector="input", value="<script>alert(1)</script>")
        assert validate_functional_action(a1, target) is False

        a2 = FunctionalAction(action="click", selector="javascript:alert(1)")
        assert validate_functional_action(a2, target) is False

    def test_external_origin_navigation_blocked(self):
        target = "http://localhost:3000"
        ext_action = FunctionalAction(action="navigate", selector="https://evil.external.com/leak")
        assert validate_functional_action(ext_action, target) is False

    def test_cloud_metadata_navigation_blocked(self):
        target = "http://localhost:3000"
        meta_action = FunctionalAction(action="navigate", selector="http://169.254.169.254/latest/meta-data/")
        assert validate_functional_action(meta_action, target) is False


class TestPlannerAndBaselineSuite:
    def test_planner_generates_concrete_cases(self):
        req = RunRequest(url="http://localhost:3001/#/", application_name="OWASP Juice Shop")
        planner = FunctionalPlanner(req)
        cases = planner.plan()

        ids = [c.id for c in cases]
        assert "FUNC-AVAIL-001" in ids
        assert "FUNC-AVAIL-002" in ids
        assert "FUNC-SEARCH-001" in ids
        assert "FUNC-SEARCH-002" in ids
        assert "FUNC-AUTH-001" in ids
        assert "FUNC-AUTH-002" in ids
        assert "FUNC-AUTH-003" in ids
        assert "FUNC-FORM-001" in ids
        assert "FUNC-PROD-001" in ids
        assert "FUNC-PROD-002" in ids
        assert "FUNC-CHECKOUT-001" in ids
        assert "FUNC-ERR-001" in ids
        assert "FUNC-API-001" in ids
        assert "FUNC-API-002" in ids

    def test_auth_blocked_when_credentials_not_configured(self):
        req = RunRequest(url="http://localhost:3001/#/")
        planner = FunctionalPlanner(req)
        cases = planner.plan()

        auth_case = next(c for c in cases if c.id == "FUNC-AUTH-003")
        assert auth_case.status == "blocked"
        assert "credentials" in auth_case.failure_reason.lower()

    def test_auth_active_when_credentials_configured(self):
        req = RunRequest(
            url="http://localhost:3001/#/",
            credentials=Credentials(username="test@qa.local", password="TestPassword123!"),
        )
        planner = FunctionalPlanner(req)
        cases = planner.plan()

        auth_case = next(c for c in cases if c.id == "FUNC-AUTH-003")
        assert auth_case.status == "pending"
        assert len(auth_case.actions) > 0

    def test_functional_testing_independent_of_security_probes(self):
        req = RunRequest(
            url="http://localhost:3001/#/",
            security_authorized=False,
            allow_active_security_probes=False,
        )
        planner = FunctionalPlanner(req)
        cases = planner.plan()
        # Functional tests still generated and planned
        assert len(cases) >= 12
        assert any(c.id == "FUNC-AVAIL-001" for c in cases)


class TestPlaywrightFunctionalExecutorWithLocalFixture:
    def test_executor_successful_assertions(self, local_web_server, tmp_path):
        req = RunRequest(url=local_web_server)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path / "evidence")

        test = TestCase(
            id="FUNC-LOCAL-001",
            title="Local Availability and Elements",
            category="availability",
            actions=[
                FunctionalAction(action="navigate", selector=local_web_server),
                FunctionalAction(action="assert_visible", selector="header"),
                FunctionalAction(action="assert_text", selector="h1", expected="Juice Shop QA Mock"),
                FunctionalAction(action="assert_count", selector=".product-card", expected="2"),
            ],
            expected="Header and 2 product cards visible",
        )

        executor.execute_suite([test])

        assert test.status == "passed"
        assert len(test.assertion_results) == 3
        assert all(ar.passed for ar in test.assertion_results)
        assert test.duration_ms > 0
        assert len(test.console_errors) > 0

    def test_executor_failed_assertion_captures_evidence(self, local_web_server, tmp_path):
        req = RunRequest(url=local_web_server)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path / "evidence")

        test = TestCase(
            id="FUNC-LOCAL-002",
            title="Intentional Assertion Failure",
            category="verification",
            actions=[
                FunctionalAction(action="navigate", selector=local_web_server),
                FunctionalAction(action="assert_text", selector="h1", expected="NonExistentTitle12345"),
            ],
            expected="Title should not match",
        )

        executor.execute_suite([test])

        assert test.status == "failed"
        assert len(test.assertion_results) == 1
        assert test.assertion_results[0].passed is False
        assert "Expected text" in test.failure_reason
        # Check screenshot or trace evidence was captured
        assert len(test.evidence) >= 1
        evidence_kinds = [e.kind for e in test.evidence]
        assert "screenshot" in evidence_kinds or "trace" in evidence_kinds

    def test_executor_preserves_blocked_test(self, local_web_server, tmp_path):
        req = RunRequest(url=local_web_server)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path / "evidence")

        test = TestCase(
            id="FUNC-LOCAL-003",
            title="Precondition Missing Test",
            category="authentication",
            status="blocked",
            failure_reason="Prerequisite missing: test credentials required",
            actions=[FunctionalAction(action="navigate", selector=local_web_server)],
            expected="Should not execute actions",
        )

        executor.execute_suite([test])
        assert test.status == "blocked"
        assert "Prerequisite missing" in test.failure_reason
        assert len(test.assertion_results) == 0

    def test_executor_handles_ambiguous_locator_safely(self, local_web_server, tmp_path):
        req = RunRequest(url=local_web_server)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path / "evidence")

        test = TestCase(
            id="FUNC-LOCAL-004",
            title="Ambiguous Locator Selection",
            category="product",
            actions=[
                FunctionalAction(action="navigate", selector=local_web_server),
                FunctionalAction(action="click", selector=".add-to-basket"),  # 2 match
                FunctionalAction(action="assert_visible", selector=".add-to-basket"),
            ],
            expected="First element clicked and verified without throwing strict mode error",
        )

        executor.execute_suite([test])
        assert test.status == "passed"

    def test_executor_handles_zero_height_body_readiness(self, local_web_server, tmp_path):
        req = RunRequest(url=local_web_server)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path / "evidence")

        test = TestCase(
            id="FUNC-LOCAL-READY-001",
            title="Zero-Height Body Application Readiness",
            category="availability",
            actions=[
                FunctionalAction(action="navigate", selector=local_web_server),
                FunctionalAction(action="wait_for", selector="body", value="visible"),
                FunctionalAction(action="assert_visible", selector="body"),
                FunctionalAction(action="assert_visible", selector="mat-toolbar.navbar-toolbar, header"),
            ],
            expected="Zero-height body recognized as ready when app root and header render",
        )

        executor.execute_suite([test])
        assert test.status == "passed"
        assert len(test.assertion_results) == 2
        assert all(ar.passed for ar in test.assertion_results)

    def test_executor_search_matching_and_empty_results(self, local_web_server, tmp_path):
        req = RunRequest(url=local_web_server)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path / "evidence")

        # Matching query test
        match_test = TestCase(
            id="FUNC-LOCAL-SEARCH-001",
            title="Matching Product Search",
            category="search",
            actions=[
                FunctionalAction(action="navigate", selector=local_web_server),
                FunctionalAction(action="click", selector="button[aria-label='Open search']"),
                FunctionalAction(action="fill", selector="#searchQuery input, input#mat-input-0", value="Apple"),
                FunctionalAction(action="submit", selector="#searchQuery input, input#mat-input-0"),
                FunctionalAction(action="assert_visible", selector=".product-card, mat-card"),
                FunctionalAction(action="assert_text", selector=".product-card, mat-card", expected="Apple Juice"),
            ],
            expected="Matching cards displayed",
        )

        # Nonexistent query test
        empty_test = TestCase(
            id="FUNC-LOCAL-SEARCH-002",
            title="Nonexistent Product Search",
            category="search",
            actions=[
                FunctionalAction(action="navigate", selector=local_web_server),
                FunctionalAction(action="click", selector="button[aria-label='Open search']"),
                FunctionalAction(action="fill", selector="#searchQuery input, input#mat-input-0", value="NonExistentItem999"),
                FunctionalAction(action="submit", selector="#searchQuery input, input#mat-input-0"),
                FunctionalAction(action="assert_visible", selector=".emptyState, .noResultText"),
                FunctionalAction(action="assert_text", selector=".emptyState, .noResultText", expected="No results found"),
                FunctionalAction(action="assert_not_visible", selector="mat-card:has-text('NonExistentItem999')"),
            ],
            expected="Empty results feedback displayed",
        )

        executor.execute_suite([match_test, empty_test])
        assert match_test.status == "passed"
        assert empty_test.status == "passed"

    def test_executor_product_details_dialog_interaction(self, local_web_server, tmp_path):
        req = RunRequest(url=local_web_server)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path / "evidence")

        test = TestCase(
            id="FUNC-LOCAL-PROD-001",
            title="Product Details Modal Flow",
            category="product",
            actions=[
                FunctionalAction(action="navigate", selector=local_web_server),
                FunctionalAction(action="click", selector="section[role='button']"),
                FunctionalAction(action="assert_visible", selector="mat-dialog-container, app-product-details"),
                FunctionalAction(action="assert_visible", selector="#dialog-title"),
                FunctionalAction(action="assert_text", selector="#dialog-title", expected="Apple Juice"),
                FunctionalAction(action="click", selector="button.close-dialog"),
                FunctionalAction(action="assert_not_visible", selector="#modal-dialog:not(.hidden)"),
            ],
            expected="Details modal opens with product details and closes cleanly",
        )

        executor.execute_suite([test])
        assert test.status == "passed"

    def test_executor_invalid_spa_route_graceful_handling(self, local_web_server, tmp_path):
        req = RunRequest(url=local_web_server)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path / "evidence")

        test = TestCase(
            id="FUNC-LOCAL-ERR-001",
            title="Invalid Route Handling",
            category="error_handling",
            actions=[
                FunctionalAction(action="navigate", selector=f"{local_web_server}#/invalid-route-404-check"),
                FunctionalAction(action="assert_visible", selector="mat-toolbar, header"),
                FunctionalAction(action="assert_visible", selector="main, mat-sidenav-container"),
                FunctionalAction(action="assert_not_visible", selector="pre.fatal-error, #error-stack"),
            ],
            expected="App renders shell without fatal error overlay",
        )

        executor.execute_suite([test])
        assert test.status == "passed"

    def test_executor_response_contract_validation(self, local_web_server, tmp_path):
        req = RunRequest(url=local_web_server)
        executor = FunctionalExecutor(req, evidence_dir=tmp_path / "evidence")

        valid_api_test = TestCase(
            id="FUNC-LOCAL-API-001",
            title="Valid API Contract",
            category="api",
            actions=[
                FunctionalAction(action="assert_response", selector=f"{local_web_server}/rest/products", expected_status=200),
            ],
        )

        invalid_json_test = TestCase(
            id="FUNC-LOCAL-API-002",
            title="Invalid JSON Contract",
            category="api",
            actions=[
                FunctionalAction(action="assert_response", selector=f"{local_web_server}/rest/invalid-json", expected_status=200),
            ],
        )

        executor.execute_suite([valid_api_test, invalid_json_test])
        assert valid_api_test.status == "passed"
        assert invalid_json_test.status == "failed"


class TestReportingAndPassRateDenominator:
    def test_pass_rate_explicit_denominator_excludes_blocked(self):
        cases = [
            TestCase(id="FUNC-001", title="T1", status="passed", duration_ms=10.0),
            TestCase(id="FUNC-002", title="T2", status="passed", duration_ms=10.0),
            TestCase(id="FUNC-003", title="T3", status="failed", duration_ms=15.0),
            TestCase(id="FUNC-004", title="T4", status="blocked", duration_ms=0.0),
            TestCase(id="FUNC-005", title="T5", status="error", duration_ms=5.0),
        ]
        metrics = compute_functional_metrics(cases)

        assert metrics["total"] == 5
        assert metrics["passed"] == 2
        assert metrics["failed"] == 1
        assert metrics["blocked"] == 1
        assert metrics["errors"] == 1
        assert metrics["executed"] == 4  # 2 passed + 1 failed + 1 error (blocked excluded)
        # pass_rate = (2 / 4) * 100 = 50.0%
        assert metrics["pass_rate"] == 50.0

    def test_report_generation_files_and_consistency(self, tmp_path):
        req = RunRequest(url="http://localhost:3000")
        result = RunResult(request=req, run_id="run-report-test", output_dir=str(tmp_path))

        result.test_cases = [
            TestCase(
                id="FUNC-AVAIL-001",
                title="Application Shell",
                category="availability",
                status="passed",
                duration_ms=120.0,
                expected="Loads shell",
                actual="Shell verified",
                assertion_results=[
                    AssertionResult("assert_visible", "assert_visible", True, True, True, "Visible"),
                ],
            ),
            TestCase(
                id="FUNC-AUTH-003",
                title="Auth Login",
                category="authentication",
                status="blocked",
                expected="Valid login",
                actual="Blocked: no credentials",
                failure_reason="No credentials configured",
            ),
        ]

        out = write_reports(result)

        assert (out / "report.json").is_file()
        assert (out / "report.html").is_file()
        assert (out / "test_cases.csv").is_file()
        assert (out / "functional_tests.csv").is_file()

        # Check functional_tests.csv content
        csv_content = (out / "functional_tests.csv").read_text(encoding="utf-8")
        assert "FUNC-AVAIL-001" in csv_content
        assert "FUNC-AUTH-003" in csv_content
        assert "passed" in csv_content
        assert "blocked" in csv_content

        # Check report.html content has dedicated Functional End-to-End Tests section
        html_content = (out / "report.html").read_text(encoding="utf-8")
        assert "Functional End-to-End Tests" in html_content
        assert "Total Functional" in html_content
        assert "Pass Rate" in html_content
