"""Regression tests for Phase 5: Application Coverage Intelligence.

Validates:
- Duplicate elements and transitions handling
- Avoidance of unobserved routes
- Hash-based navigation and SPA routing
- Failed, blocked, attempted, and verified transitions
- Coverage metric calculations with exact denominators
- Missing or incomplete evidence handling
- Risk-ranking determinism
- AI-provider failure and heuristic fallback
- Safety restrictions (payment/checkout blocked)
- Secret redaction
"""
import pytest
from qa_agent.core.models import (
    AssertionResult,
    CoverageGap,
    FunctionalAction,
    PageSnapshot,
    RunRequest,
    RunResult,
    TestCase,
)
from qa_agent.logic.state_intelligence import extract_node_url
from qa_agent.logic.coverage import (
    analyze_coverage,
    analyze_coverage_gaps,
    build_interaction_graph,
    calculate_coverage_metrics,
    canonical_state_url,
    extract_stable_element_id,
    generate_risk_based_tests,
)
from qa_agent.logic.safety import is_workflow_mutation_authorized, same_origin


def test_canonical_state_url_hash_based_navigation():
    base = "http://localhost:3001"
    # Root with hash
    assert canonical_state_url("http://localhost:3001/#/", base) == "http://localhost:3001/#/"
    # Relative hash routes
    assert canonical_state_url("#/search", base) == "http://localhost:3001/#/search"
    assert canonical_state_url("#/login", base) == "http://localhost:3001/#/login"
    # Trailing slash normalization on fragment
    assert canonical_state_url("http://localhost:3001/#/search/", base) == "http://localhost:3001/#/search"
    # Non-hash path
    assert canonical_state_url("http://localhost:3001/rest/admin", base) == "http://localhost:3001/rest/admin"


def test_duplicate_elements_and_transitions():
    p1 = PageSnapshot(
        url="http://localhost:3001/#/",
        title="OWASP Juice Shop",
        interactive_elements=[
            {"tag": "button", "id": "search-btn", "aria_label": "Search", "text": "Search"},
            {"tag": "button", "id": "search-btn", "aria_label": "Search", "text": "Search"},  # duplicate
            {"tag": "input", "name": "search", "aria_label": "Search field", "text": ""},
        ],
        links=["http://localhost:3001/#/search", "http://localhost:3001/#/search"],  # duplicate link
    )
    nodes, edges = build_interaction_graph([p1], [], base_url="http://localhost:3001")

    # Verify duplicate elements are deduped on node
    node = nodes["http://localhost:3001/#/"]
    assert len(node.interactive_elements) == 2

    # Verify duplicate transition edges are deduped
    search_edges = [e for e in edges.values() if extract_node_url(e.target) == "http://localhost:3001/#/search"]
    assert len(search_edges) == 1
    assert search_edges[0].status == "untested"


def test_unobserved_routes_not_invented():
    p1 = PageSnapshot(
        url="http://localhost:3001/#/",
        title="OWASP Juice Shop",
        links=["http://localhost:3001/#/about"],
    )
    nodes, edges = build_interaction_graph([p1], [], base_url="http://localhost:3001")

    # Only observed URLs exist in nodes
    assert "http://localhost:3001/#/" in nodes
    assert "http://localhost:3001/#/about" in nodes
    assert "http://localhost:3001/#/unobserved_invented_route" not in nodes

    # Visited vs Discovered
    assert nodes["http://localhost:3001/#/"].visited is True
    assert nodes["http://localhost:3001/#/about"].visited is False


def test_failed_and_blocked_transitions():
    tc_passed = TestCase(
        id="FUNC-NAV-001",
        title="Search Navigation",
        category="navigation",
        page_url="http://localhost:3001/#/",
        status="passed",
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/search")],
    )
    tc_failed = TestCase(
        id="FUNC-AUTH-001",
        title="Failed Login",
        category="auth",
        page_url="http://localhost:3001/#/login",
        status="failed",
        actions=[FunctionalAction(action="click", selector="#loginButton")],
    )
    tc_blocked = TestCase(
        id="FUNC-CHECKOUT-001",
        title="Blocked Checkout",
        category="checkout",
        page_url="http://localhost:3001/#/checkout",
        status="blocked",
        failure_reason="Prerequisites missing",
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/payment")],
    )

    nodes, edges = build_interaction_graph([], [tc_passed, tc_failed, tc_blocked], base_url="http://localhost:3001")

    # Verify edge statuses
    passed_edge = next(e for e in edges.values() if extract_node_url(e.target) == "http://localhost:3001/#/search")
    assert passed_edge.status == "verified"

    blocked_edge = next(e for e in edges.values() if extract_node_url(e.target) == "http://localhost:3001/#/payment")
    assert blocked_edge.status == "blocked"

    metrics = calculate_coverage_metrics(nodes, edges, [tc_passed, tc_failed, tc_blocked])
    assert metrics["verified_transitions"] == 1
    assert metrics["blocked_transitions"] == 1
    # Blocked transition must NOT be counted as verified or passed
    assert metrics["verified_transitions"] < metrics["discovered_transitions"]


def test_coverage_calculations_and_invariants():
    nodes, edges = build_interaction_graph(
        pages=[
            PageSnapshot(
                url="http://localhost:3001/#/",
                interactive_elements=[
                    {"tag": "button", "id": "btn1", "aria_label": "Btn 1"},
                    {"tag": "input", "id": "inp1", "name": "query"},
                ],
                links=["http://localhost:3001/#/catalog"],
            ),
            PageSnapshot(
                url="http://localhost:3001/#/catalog",
                interactive_elements=[
                    {"tag": "button", "id": "buy1", "aria_label": "Add to Basket"},
                ],
            ),
        ],
        test_cases=[
            TestCase(
                id="TEST-001",
                title="Search test",
                category="ui",
                page_url="http://localhost:3001/#/",
                status="passed",
                actions=[FunctionalAction(action="fill", selector="#inp1", value="juice")],
                assertion_results=[
                    AssertionResult(name="check1", assertion_type="visible", expected="inp1", actual="inp1", passed=True),
                ],
            )
        ],
        base_url="http://localhost:3001",
    )

    metrics = calculate_coverage_metrics(nodes, edges, [TestCase(
        id="TEST-001", title="Search", category="ui", status="passed",
        actions=[FunctionalAction(action="fill", selector="#inp1", value="juice")],
        assertion_results=[AssertionResult(name="check1", assertion_type="visible", expected="inp1", actual="inp1", passed=True)]
    )])

    # Pages: 2 discovered, 2 visited -> 100%
    assert metrics["discovered_pages"] == 2
    assert metrics["visited_pages"] == 2
    assert metrics["page_coverage_pct"] == 100.0

    # Elements: 3 observed (btn1, inp1, buy1), 1 exercised (inp1) -> 33.3%
    assert metrics["observed_interactive_elements"] == 3
    assert metrics["exercised_interactive_elements"] == 1
    assert metrics["element_coverage_pct"] == 33.3

    # Assertions: 1 executed, 1 passed -> 100%
    assert metrics["assertions_executed"] == 1
    assert metrics["assertions_passed"] == 1
    assert metrics["assertion_pass_rate_pct"] == 100.0


def test_missing_or_incomplete_evidence_handling():
    # Empty snapshots, empty actions, None fields
    nodes, edges = build_interaction_graph([], [], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [])

    assert metrics["discovered_pages"] == 0
    assert metrics["page_coverage_pct"] == 0.0
    assert metrics["observed_interactive_elements"] == 0
    assert metrics["element_coverage_pct"] == 0.0
    assert metrics["discovered_transitions"] == 0
    assert metrics["transition_coverage_pct"] == 0.0
    assert metrics["assertions_executed"] == 0
    assert metrics["assertion_pass_rate_pct"] == 0.0

    gaps = analyze_coverage_gaps(nodes, edges, [], [])
    assert isinstance(gaps, list)


def test_risk_ranking_determinism():
    p_auth = PageSnapshot(
        url="http://localhost:3001/#/login",
        interactive_elements=[
            {"tag": "input", "id": "email"},
            {"tag": "input", "id": "password"},
            {"tag": "button", "id": "login-btn"},
        ],
        links=["http://localhost:3001/#/register"],
    )
    p_about = PageSnapshot(
        url="http://localhost:3001/#/about",
        interactive_elements=[],
    )

    nodes, edges = build_interaction_graph([p_auth, p_about], [], base_url="http://localhost:3001")
    gaps_run1 = analyze_coverage_gaps(nodes, edges, [], [p_auth, p_about])
    gaps_run2 = analyze_coverage_gaps(nodes, edges, [], [p_auth, p_about])

    # Deterministic ranking and order
    assert len(gaps_run1) == len(gaps_run2)
    assert [g.id for g in gaps_run1] == [g.id for g in gaps_run2]
    assert [g.score for g in gaps_run1] == [g.score for g in gaps_run2]

    # Auth route with forms must rank higher than general about route
    auth_gap = next(g for g in gaps_run1 if "login" in g.target)
    about_gap = next(g for g in gaps_run1 if "about" in g.target)
    assert auth_gap.score > about_gap.score
    assert auth_gap.priority == "high"


def test_ai_provider_failure_and_heuristic_fallback():
    class FailingReasoner:
        available = True
        def _ask_json(self, *args, **kwargs):
            raise RuntimeError("API quota exhausted (HTTP 429)")

    req = RunRequest(url="http://localhost:3001")
    gaps = [
        CoverageGap(
            id="GAP-PAGE-001",
            category="page_route",
            target="http://localhost:3001/#/contact",
            priority="high",
            score=60.0,
            reasons=["Untested feedback route", "Contains feedback forms"],
            source_observation="Discovered state: http://localhost:3001/#/contact",
        )
    ]

    tests = generate_risk_based_tests(gaps, req, [], [], reasoner=FailingReasoner())
    assert len(tests) >= 1
    # Fallback to heuristic
    assert tests[0].provenance == "heuristic"
    assert "feedback" in tests[0].title.lower() or "contact" in tests[0].title.lower()
    assert tests[0].source_observation == gaps[0].source_observation


def test_safety_restrictions_permanent_payment_block():
    req_local_mut = RunRequest(url="http://localhost:3001", allow_mutations=True)
    # Mutation authorization must NOT permit real payment or checkout purchases even when allow_mutations=True
    assert is_workflow_mutation_authorized(req_local_mut, category="payment") is False
    assert is_workflow_mutation_authorized(req_local_mut, category="checkout_purchase") is False
    assert is_workflow_mutation_authorized(req_local_mut, category="real_payment") is False
    assert is_workflow_mutation_authorized(req_local_mut, category="order_completion") is False
    assert is_workflow_mutation_authorized(req_local_mut, category="payment_submission") is False

    # Ordinary safe test mutations are authorized on local target when allow_mutations=True
    assert is_workflow_mutation_authorized(req_local_mut, category="cart") is True
    assert is_workflow_mutation_authorized(req_local_mut, category="feedback") is True

    # When on production target without allow_production, even ordinary test mutations are blocked
    req_prod = RunRequest(url="https://production-target.example.com", environment="prod", allow_mutations=False)
    assert is_workflow_mutation_authorized(req_prod, category="cart") is False


def test_secret_redaction_in_run_result():
    from qa_agent.core.models import Credentials
    req = RunRequest(
        url="http://localhost:3001",
        credentials=Credentials(username="testuser", password="secret-password-1234"),
    )
    result = RunResult(
        request=req,
        run_id="testrun123",
        ai_metadata={"api_key": "gemini-secret-key-9999", "provider": "gemini"},
    )
    data = result.to_dict()

    # Redaction checks
    assert data["request"]["credentials"]["password"] != "secret-password-1234"
    assert "[REDACTED" in data["request"]["credentials"]["password"]
    assert "api_key" not in data.get("ai_metadata", {})


def test_mutually_exclusive_transitions_partition_invariant():
    """Verify that discovered transitions partition strictly into verified, failed, blocked, and untested."""
    from qa_agent.core.models import StepResult
    # 4 distinct transitions
    tc_verified = TestCase(
        id="TC-VERIFIED", title="Verified Nav", category="navigation", page_url="http://localhost:3001/#/",
        status="passed",
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/search")],
        step_results=[StepResult(step_number=0, description="Nav search", action="navigate", expected_state="search", actual_state="http://localhost:3001/#/search", status="passed")],
    )
    tc_failed = TestCase(
        id="TC-FAILED", title="Failed Nav", category="navigation", page_url="http://localhost:3001/#/",
        status="failed",
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/broken")],
        step_results=[StepResult(step_number=0, description="Nav broken", action="navigate", expected_state="broken", actual_state="Timeout", status="failed")],
    )
    tc_blocked = TestCase(
        id="TC-BLOCKED", title="Blocked Nav", category="navigation", page_url="http://localhost:3001/#/",
        status="blocked",
        failure_reason="Prerequisites missing",
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/admin")],
    )
    # Page with an unexercised link -> untested transition
    p_home = PageSnapshot(
        url="http://localhost:3001/#/",
        links=["http://localhost:3001/#/contact"],
    )

    nodes, edges = build_interaction_graph([p_home], [tc_verified, tc_failed, tc_blocked], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [tc_verified, tc_failed, tc_blocked])

    disc = metrics["discovered_transitions"]
    v = metrics["verified_transitions"]
    f = metrics["failed_transitions"]
    b = metrics["blocked_transitions"]
    u = metrics["untested_transitions"]
    att = metrics["attempted_transitions"]

    # Fundamental Invariant: discovered == verified + failed + blocked + untested
    assert disc == v + f + b + u, f"Discovered ({disc}) != V({v}) + F({f}) + B({b}) + U({u})"
    # Derived aggregate: attempted == verified + failed
    assert att == v + f
    assert v == 1
    assert f == 1
    assert b == 1
    assert u >= 1
    # Percentage is verified / discovered
    expected_pct = round((v / disc) * 100.0, 1)
    assert metrics["transition_coverage_pct"] == expected_pct


def test_contradictory_and_missing_transition_evidence():
    """Verify that a transition cannot be verified when step evidence failed or is missing."""
    from qa_agent.core.models import StepResult

    # Test marked 'passed' at top level, but navigation step specifically failed!
    tc_contradictory = TestCase(
        id="TC-CONTRADICTORY",
        title="Flaky Step",
        category="navigation",
        page_url="http://localhost:3001/#/",
        status="passed",  # Top level claimed passed
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/profile")],
        step_results=[StepResult(step_number=0, description="Nav profile", action="navigate", expected_state="profile", actual_state="404 Not Found", status="failed")],
    )

    nodes, edges = build_interaction_graph([], [tc_contradictory], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [tc_contradictory])

    prof_edge = next(e for e in edges.values() if "profile" in e.target)
    # Must NOT be verified because step execution failed
    assert prof_edge.status == "failed"
    assert prof_edge.status != "verified"
    assert metrics["verified_transitions"] == 0
    assert metrics["failed_transitions"] == 1


def test_zero_eligible_entities_and_empty_assertions():
    """Verify that zero assertions executed reports 0.0% pass rate, not a misleading 100%."""
    nodes, edges = build_interaction_graph([], [], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [])

    assert metrics["discovered_pages"] == 0
    assert metrics["page_coverage_pct"] == 0.0
    assert "0.0% (0 of 0 discovered application routes visited)" in metrics["page_coverage_explanation"]

    assert metrics["observed_interactive_elements"] == 0
    assert metrics["element_coverage_pct"] == 0.0
    assert "0.0% (0 of 0 observed interactive elements exercised)" in metrics["element_coverage_explanation"]

    assert metrics["discovered_transitions"] == 0
    assert metrics["transition_coverage_pct"] == 0.0
    assert "0.0% (0 of 0 discovered state transitions verified" in metrics["transition_coverage_explanation"]

    # Assertion Pass Rate Invariant: 0 executed -> 0.0% (never 100%)
    assert metrics["assertions_executed"] == 0
    assert metrics["assertions_passed"] == 0
    assert metrics["assertion_pass_rate_pct"] == 0.0
    assert "0 of 0 assertions executed" in metrics["assertion_pass_rate_explanation"]


def test_incremental_coverage_gain_tracking():
    """Verify incremental coverage gain calculation tracks progression and detects duplicate/redundant tests."""
    from qa_agent.core.models import StepResult
    from qa_agent.logic.coverage import calculate_incremental_coverage

    p_init = PageSnapshot(
        url="http://localhost:3001/#/",
        interactive_elements=[
            {"tag": "input", "id": "search-input", "aria_label": "Search"},
            {"tag": "button", "id": "search-btn", "aria_label": "Search Button"},
            {"tag": "button", "id": "login-btn", "aria_label": "Login"},
        ],
        links=["http://localhost:3001/#/search"],
    )

    tc1 = TestCase(
        id="TC-001",
        title="Search Workflow",
        provenance="heuristic",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[
            FunctionalAction(action="fill", selector="#search-input", value="apple"),
            FunctionalAction(action="click", selector="#search-btn"),
            FunctionalAction(action="navigate", selector="http://localhost:3001/#/search"),
        ],
        step_results=[
            StepResult(step_number=0, description="fill", action="fill", expected_state="apple", actual_state="apple", status="passed"),
            StepResult(step_number=1, description="click", action="click", expected_state="clicked", actual_state="clicked", status="passed"),
            StepResult(step_number=2, description="navigate", action="navigate", expected_state="search", actual_state="http://localhost:3001/#/search", status="passed"),
        ],
        assertion_results=[
            AssertionResult(name="search_results", assertion_type="visible", expected="results", actual="results", passed=True),
        ],
    )

    # Identical repeat of TC-001
    tc1_repeat = TestCase(
        id="TC-001-REPEAT",
        title="Search Workflow Duplicate",
        provenance="predefined",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[
            FunctionalAction(action="fill", selector="#search-input", value="apple"),
            FunctionalAction(action="click", selector="#search-btn"),
            FunctionalAction(action="navigate", selector="http://localhost:3001/#/search"),
        ],
        step_results=[
            StepResult(step_number=0, description="fill", action="fill", expected_state="apple", actual_state="apple", status="passed"),
            StepResult(step_number=1, description="click", action="click", expected_state="clicked", actual_state="clicked", status="passed"),
            StepResult(step_number=2, description="navigate", action="navigate", expected_state="search", actual_state="http://localhost:3001/#/search", status="passed"),
        ],
        assertion_results=[
            AssertionResult(name="search_results", assertion_type="visible", expected="results", actual="results", passed=True),
        ],
    )

    # TC2: exercises previously unexercised button #login-btn
    tc2 = TestCase(
        id="TC-002",
        title="Login Click",
        provenance="ai_generated",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[
            FunctionalAction(action="click", selector="#login-btn"),
        ],
        step_results=[
            StepResult(step_number=0, description="click", action="click", expected_state="clicked", actual_state="clicked", status="passed"),
        ],
    )

    nodes, edges = build_interaction_graph([p_init], [tc1, tc1_repeat, tc2], base_url="http://localhost:3001")
    gains = calculate_incremental_coverage([tc1, tc1_repeat, tc2], nodes, edges)

    assert len(gains) == 3

    # TC-001 must have received coverage credit
    assert gains[0]["test_id"] == "TC-001"
    assert gains[0]["credit_awarded"] is True
    assert len(gains[0]["newly_exercised_elements"]) > 0
    assert len(gains[0]["newly_verified_transitions"]) > 0
    assert gains[0]["additional_assertions_evaluated"] == 1

    # TC-001-REPEAT must have received ZERO incremental credit
    assert gains[1]["test_id"] == "TC-001-REPEAT"
    assert gains[1]["credit_awarded"] is False
    assert len(gains[1]["newly_exercised_elements"]) == 0
    assert len(gains[1]["newly_verified_transitions"]) == 0
    assert gains[1]["additional_assertions_evaluated"] == 0
    assert "duplicate" in gains[1]["credit_summary"].lower() or "0 incremental" in gains[1]["credit_summary"].lower() or "redundant" in gains[1]["credit_summary"].lower()

    # TC-002 exercises a new element -> receives credit
    assert gains[2]["test_id"] == "TC-002"
    assert gains[2]["credit_awarded"] is True
    assert len(gains[2]["newly_exercised_elements"]) >= 1


def test_sqlite_persistence_and_report_regeneration(tmp_path):
    """Verify SQLite storage, load fidelity, and artifact report regeneration consistency."""
    from qa_agent.core.database import save_run, get_run_record, get_run_test_cases
    from qa_agent.exports.reporting import write_reports
    import json

    db_file = tmp_path / "test_qa.sqlite"
    db_url = str(db_file)
    output_dir = tmp_path / "artifacts"

    req = RunRequest(url="http://localhost:3001", application_name="Juice Shop Integrity Test")
    p1 = PageSnapshot(
        url="http://localhost:3001/#/",
        title="OWASP Juice Shop",
        interactive_elements=[{"tag": "button", "id": "basket-btn", "aria_label": "Basket"}],
        links=["http://localhost:3001/#/basket"],
    )
    tc1 = TestCase(
        id="FUNC-BASKET-001",
        title="View Basket",
        category="functional",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[FunctionalAction(action="click", selector="#basket-btn")],
        rationale="Verify shopping basket access",
        source_observation="Observed button #basket-btn",
    )

    result = RunResult(
        request=req,
        run_id="run_integ_01",
        status="completed",
        pages=[p1],
        test_cases=[tc1],
        output_dir=str(output_dir),
    )

    cov_result = analyze_coverage(result, req)
    result.coverage = cov_result

    # Save to SQLite
    save_run(result, db_url=db_url)

    # Verify run record in SQLite
    rec = get_run_record("run_integ_01", db_url=db_url)
    assert rec is not None
    assert rec["run_id"] == "run_integ_01"
    assert rec["coverage_json"] is not None

    cov_loaded = json.loads(rec["coverage_json"])
    assert "metrics" in cov_loaded
    assert cov_loaded["metrics"]["discovered_transitions"] == cov_result["metrics"]["discovered_transitions"]
    assert len(cov_loaded["incremental_gains"]) == len(cov_result["incremental_gains"])

    # Verify TestCase reconstruction
    tcs = get_run_test_cases("run_integ_01", db_url=db_url)
    assert len(tcs) == 1
    assert tcs[0].id == "FUNC-BASKET-001"
    assert tcs[0].rationale == "Verify shopping basket access"
    assert tcs[0].source_observation == "Observed button #basket-btn"

    # Write reports & verify coverage.csv, report.html, report.json consistency
    art_dir = write_reports(result)
    assert (art_dir / "report.json").is_file()
    assert (art_dir / "report.html").is_file()
    assert (art_dir / "coverage.csv").is_file()

    csv_content = (art_dir / "coverage.csv").read_text(encoding="utf-8")
    assert "page_coverage" in csv_content
    assert "transition_coverage" in csv_content
    assert "incremental_gain" in csv_content

    html_content = (art_dir / "report.html").read_text(encoding="utf-8")
    assert "Application Coverage Intelligence" in html_content
    assert "Transition State Partition" in html_content
    assert "Incremental Coverage Gains" in html_content


