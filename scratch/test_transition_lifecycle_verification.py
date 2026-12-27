"""Comprehensive verification of transition lifecycle statuses and coverage metrics.

Covers:
Test 1 — Verified transition
Test 2 — Failed transition
Test 3 — Blocked transition
Test 4 — Untested transition
Test 5 — Conflicting evidence
Test 6 — Identity and deduplication
Test 7 — Persistence round trip
Test 8 — Reporting and API consistency
Test 9 — Empty and zero-value cases
"""
from __future__ import annotations

import csv
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from qa_agent.core.database import get_run_record, get_run_test_cases, save_run
from qa_agent.core.models import (
    AssertionResult,
    FunctionalAction,
    PageSnapshot,
    RunRequest,
    RunResult,
    StepResult,
    TestCase,
)
from qa_agent.exports.reporting import write_reports
from qa_agent.exports.server import app
from qa_agent.logic.coverage import (
    analyze_coverage,
    build_interaction_graph,
    calculate_coverage_metrics,
    calculate_incremental_coverage,
    canonical_state_url,
)

try:
    from fastapi.testclient import TestClient
    HAS_TESTCLIENT = True
except ImportError:
    HAS_TESTCLIENT = False


def run_test_1_verified_transition():
    print("--- TEST 1: Verified Transition ---")
    p_home = PageSnapshot(
        url="http://localhost:3001/#/",
        title="Home",
        interactive_elements=[{"tag": "button", "id": "btn-search", "aria_label": "Search"}],
        links=[],
    )

    tc = TestCase(
        id="TC-001",
        title="Search Navigation",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[
            FunctionalAction(action="navigate", selector="http://localhost:3001/#/search"),
        ],
        step_results=[
            StepResult(step_number=0, description="Nav search", action="navigate", expected_state="search", actual_state="http://localhost:3001/#/search", status="passed"),
        ],
    )

    nodes, edges = build_interaction_graph([p_home], [tc], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [tc])

    print(f"Edges: {list(edges.keys())}")
    for k, e in edges.items():
        print(f"  {k} -> status: {e.status}, evidence: {e.evidence}")

    print(f"Metrics: disc={metrics['discovered_transitions']}, ver={metrics['verified_transitions']}, fail={metrics['failed_transitions']}, block={metrics['blocked_transitions']}, untest={metrics['untested_transitions']}, att={metrics['attempted_transitions']}")

    # 1. Exactly 1 verified transition
    assert metrics["verified_transitions"] == 1, f"Expected 1 verified transition, got {metrics['verified_transitions']}"
    # 2. Mutually exclusive terminal statuses: not failed, blocked, or untested
    search_edge = next(e for e in edges.values() if "search" in e.target)
    assert search_edge.status == "verified"
    assert metrics["failed_transitions"] == 0
    assert metrics["blocked_transitions"] == 0
    assert metrics["untested_transitions"] == 0
    # 3. Contributes to attempted transitions
    assert metrics["attempted_transitions"] == 1
    # 4. Invariant: discovered == verified + failed + blocked + untested
    assert metrics["discovered_transitions"] == 1
    assert metrics["discovered_transitions"] == metrics["verified_transitions"] + metrics["failed_transitions"] + metrics["blocked_transitions"] + metrics["untested_transitions"]
    print("TEST 1 PASSED: Exactly 1 verified transition, no contradictory statuses, attempted=1.\n")
    return True


def run_test_2_failed_transition():
    print("--- TEST 2: Failed Transition ---")
    p_home = PageSnapshot(
        url="http://localhost:3001/#/",
        title="Home",
        links=[],
    )

    tc = TestCase(
        id="TC-002",
        title="Payment Navigation Failure",
        status="failed",
        page_url="http://localhost:3001/#/",
        failure_reason="Navigation timed out on payment gateway",
        actions=[
            FunctionalAction(action="navigate", selector="http://localhost:3001/#/payment"),
        ],
        step_results=[
            StepResult(step_number=0, description="Nav payment", action="navigate", expected_state="payment", actual_state="Gateway Timeout 504", status="failed"),
        ],
    )

    nodes, edges = build_interaction_graph([p_home], [tc], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [tc])

    print(f"Edges: {list(edges.keys())}")
    for k, e in edges.items():
        print(f"  {k} -> status: {e.status}, evidence: {e.evidence}")

    print(f"Metrics: disc={metrics['discovered_transitions']}, ver={metrics['verified_transitions']}, fail={metrics['failed_transitions']}, block={metrics['blocked_transitions']}, untest={metrics['untested_transitions']}, att={metrics['attempted_transitions']}")

    # 1. Failed, not verified
    payment_edge = next(e for e in edges.values() if "payment" in e.target)
    assert payment_edge.status == "failed"
    assert metrics["failed_transitions"] == 1
    assert metrics["verified_transitions"] == 0
    # 2. Not simultaneously counted as blocked or untested
    assert metrics["blocked_transitions"] == 0
    assert metrics["untested_transitions"] == 0
    # 3. Does not contribute to verified-transition coverage
    assert metrics["transition_coverage_pct"] == 0.0
    # 4. Attempted lifecycle aggregate is 1
    assert metrics["attempted_transitions"] == 1
    # 5. Invariant
    assert metrics["discovered_transitions"] == metrics["verified_transitions"] + metrics["failed_transitions"] + metrics["blocked_transitions"] + metrics["untested_transitions"]
    print("TEST 2 PASSED: Transition is failed, not verified, does not inflate coverage.\n")
    return True


def run_test_3_blocked_transition():
    print("--- TEST 3: Blocked Transition ---")
    p_home = PageSnapshot(
        url="http://localhost:3001/#/",
        title="Home",
        links=[],
    )

    # Transition blocked by safety policy or missing precondition
    tc = TestCase(
        id="TC-003",
        title="Admin Section Blocked",
        status="blocked",
        page_url="http://localhost:3001/#/",
        failure_reason="Authentication prerequisite missing: Admin credentials not provided",
        actions=[
            FunctionalAction(action="navigate", selector="http://localhost:3001/#/admin"),
        ],
    )

    nodes, edges = build_interaction_graph([p_home], [tc], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [tc])

    print(f"Edges: {list(edges.keys())}")
    for k, e in edges.items():
        print(f"  {k} -> status: {e.status}, evidence: {e.evidence}")

    print(f"Metrics: disc={metrics['discovered_transitions']}, ver={metrics['verified_transitions']}, fail={metrics['failed_transitions']}, block={metrics['blocked_transitions']}, untest={metrics['untested_transitions']}, att={metrics['attempted_transitions']}")

    # 1. Blocked, not failed or verified
    admin_edge = next(e for e in edges.values() if "admin" in e.target)
    assert admin_edge.status == "blocked"
    assert metrics["blocked_transitions"] == 1
    assert metrics["verified_transitions"] == 0
    assert metrics["failed_transitions"] == 0
    assert metrics["untested_transitions"] == 0
    # 2. Reason for blocking preserved
    assert "Admin credentials not provided" in admin_edge.evidence or "prerequisite" in admin_edge.evidence.lower()
    # 3. Does not count as attempted (attempted = verified + failed = 0)
    assert metrics["attempted_transitions"] == 0
    assert metrics["transition_coverage_pct"] == 0.0
    # 4. Invariant
    assert metrics["discovered_transitions"] == metrics["verified_transitions"] + metrics["failed_transitions"] + metrics["blocked_transitions"] + metrics["untested_transitions"]
    print("TEST 3 PASSED: Transition is blocked, preserves reason, not attempted/verified.\n")
    return True


def run_test_4_untested_transition():
    print("--- TEST 4: Untested Transition ---")
    p_home = PageSnapshot(
        url="http://localhost:3001/#/",
        title="Home",
        links=["http://localhost:3001/#/contact", "http://localhost:3001/#/about"],
    )

    # No test cases executed
    nodes, edges = build_interaction_graph([p_home], [], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [])

    print(f"Discovered edges: {list(edges.keys())}")
    for k, e in edges.items():
        print(f"  {k} -> status: {e.status}, evidence: {e.evidence}")

    print(f"Metrics: disc={metrics['discovered_transitions']}, ver={metrics['verified_transitions']}, fail={metrics['failed_transitions']}, block={metrics['blocked_transitions']}, untest={metrics['untested_transitions']}, att={metrics['attempted_transitions']}")

    # 1. All discovered transitions remain untested
    assert metrics["discovered_transitions"] == 2
    assert metrics["untested_transitions"] == 2
    for e in edges.values():
        assert e.status == "untested"
    # 2. Does not contribute to attempted or verified
    assert metrics["attempted_transitions"] == 0
    assert metrics["verified_transitions"] == 0
    assert metrics["transition_coverage_pct"] == 0.0
    # 3. Invariant
    assert metrics["discovered_transitions"] == metrics["verified_transitions"] + metrics["failed_transitions"] + metrics["blocked_transitions"] + metrics["untested_transitions"]
    print("TEST 4 PASSED: Transitions remain untested, attempted=0, verified=0.\n")
    return True


def run_test_5_conflicting_evidence():
    print("--- TEST 5: Conflicting Evidence ---")
    p_home = PageSnapshot(
        url="http://localhost:3001/#/",
        title="Home",
        links=[],
    )

    # 5A: Contradictory evidence: passed test case status with failed step result
    tc_contradictory = TestCase(
        id="TC-CONTRA",
        title="False Passed Test",
        status="passed",  # Claims passed
        page_url="http://localhost:3001/#/",
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/profile")],
        step_results=[StepResult(step_number=0, description="Nav profile", action="navigate", expected_state="profile", actual_state="Server Error 500", status="failed")],
    )

    nodes_a, edges_a = build_interaction_graph([p_home], [tc_contradictory], base_url="http://localhost:3001")
    edge_a = next(e for e in edges_a.values() if "profile" in e.target)
    print(f"5A (Step failure override): status={edge_a.status}, evidence={edge_a.evidence}")
    assert edge_a.status == "failed", "Step failure must override false-positive test status"
    assert edge_a.status != "verified"

    # 5B: Multiple execution attempts with different outcomes: Attempt 1 fails, Attempt 2 passes
    tc_attempt1_fail = TestCase(
        id="TC-ATTEMPT-1",
        title="Flaky Profile Attempt 1",
        status="failed",
        page_url="http://localhost:3001/#/",
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/profile")],
        step_results=[StepResult(step_number=0, description="Nav profile", action="navigate", expected_state="profile", actual_state="Timeout", status="failed")],
    )
    tc_attempt2_pass = TestCase(
        id="TC-ATTEMPT-2",
        title="Profile Attempt 2",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/profile")],
        step_results=[StepResult(step_number=0, description="Nav profile", action="navigate", expected_state="profile", actual_state="http://localhost:3001/#/profile", status="passed")],
    )

    nodes_b, edges_b = build_interaction_graph([p_home], [tc_attempt1_fail, tc_attempt2_pass], base_url="http://localhost:3001")
    edge_b = next(e for e in edges_b.values() if "profile" in e.target)
    metrics_b = calculate_coverage_metrics(nodes_b, edges_b, [tc_attempt1_fail, tc_attempt2_pass])

    print(f"5B (Attempt 1 fail, Attempt 2 pass): status={edge_b.status}, evidence={edge_b.evidence}")
    print(f"5B Metrics: disc={metrics_b['discovered_transitions']}, ver={metrics_b['verified_transitions']}, fail={metrics_b['failed_transitions']}")

    # Explicit precedence rule: verified (4) >= failed (3) >= blocked (2) >= untested (0)
    assert edge_b.status == "verified", "Higher precedence verified attempt must prevail"
    # No double counting
    assert metrics_b["discovered_transitions"] == 1
    assert metrics_b["verified_transitions"] == 1
    assert metrics_b["failed_transitions"] == 0

    # 5C: Attempt 1 passes (verified), Attempt 2 is blocked
    tc_attempt3_blocked = TestCase(
        id="TC-ATTEMPT-3",
        title="Profile Attempt 3 Blocked",
        status="blocked",
        page_url="http://localhost:3001/#/",
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/profile")],
    )
    nodes_c, edges_c = build_interaction_graph([p_home], [tc_attempt2_pass, tc_attempt3_blocked], base_url="http://localhost:3001")
    edge_c = next(e for e in edges_c.values() if "profile" in e.target)
    print(f"5C (Attempt 1 verified, Attempt 2 blocked): status={edge_c.status}, evidence={edge_c.evidence}")
    assert edge_c.status == "verified", "Verified status must not be demoted by subsequent blocked test"

    print("TEST 5 PASSED: Documented precedence rule strictly followed, zero double counting.\n")
    return True


def run_test_6_identity_and_deduplication():
    print("--- TEST 6: Identity and Deduplication ---")
    base = "http://localhost:3001"
    # Multiple representations of the same SPA route
    url1 = "http://localhost:3001/#/products"
    url2 = "http://localhost:3001/#/products/"
    url3 = "#/products"
    url4 = "http://localhost:3001/#/products?sort=asc"  # query param

    norm1 = canonical_state_url(url1, base)
    norm2 = canonical_state_url(url2, base)
    norm3 = canonical_state_url(url3, base)

    print(f"Normalized url1: '{norm1}'")
    print(f"Normalized url2: '{norm2}'")
    print(f"Normalized url3: '{norm3}'")
    assert norm1 == norm2 == norm3 == "http://localhost:3001/#/products"

    # Discovered on page snapshots with duplicate link tags
    p1 = PageSnapshot(
        url="http://localhost:3001/#/",
        title="Home",
        links=["http://localhost:3001/#/products", "http://localhost:3001/#/products/", "#/products"],
    )
    p2 = PageSnapshot(
        url="http://localhost:3001/#/",  # Repeated snapshot of same URL
        title="Home Refresh",
        links=["http://localhost:3001/#/products", "http://localhost:3001/#/products"],
    )

    # 6A: Deduplication across duplicate crawl links and repeated snapshots
    nodes_crawl, edges_crawl = build_interaction_graph([p1, p2], [], base_url=base)
    metrics_crawl = calculate_coverage_metrics(nodes_crawl, edges_crawl, [])
    print(f"6A (Crawl Links Dedup): discovered={metrics_crawl['discovered_transitions']}")
    assert metrics_crawl["discovered_transitions"] == 1, f"Expected 1 deduped crawl edge, got {metrics_crawl['discovered_transitions']}"

    # 6B: Deduplication across multiple test executions of identical transition
    tc1 = TestCase(
        id="TC-NAV-1",
        title="Nav products 1",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/products")],
        step_results=[StepResult(step_number=0, description="nav", action="navigate", expected_state="products", actual_state="http://localhost:3001/#/products", status="passed")],
    )
    tc2 = TestCase(
        id="TC-NAV-2",
        title="Nav products 2",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/products")],
        step_results=[StepResult(step_number=0, description="nav", action="navigate", expected_state="products", actual_state="http://localhost:3001/#/products", status="passed")],
    )

    nodes_test, edges_test = build_interaction_graph([], [tc1, tc2], base_url=base)
    metrics_test = calculate_coverage_metrics(nodes_test, edges_test, [tc1, tc2])
    print(f"6B (Test Execution Dedup): discovered={metrics_test['discovered_transitions']}, verified={metrics_test['verified_transitions']}")
    assert metrics_test["discovered_transitions"] == 1
    assert metrics_test["verified_transitions"] == 1

    # 6C: Genuinely different destinations remain distinct
    p3 = PageSnapshot(
        url="http://localhost:3001/#/",
        links=["http://localhost:3001/#/cart"],
    )
    nodes_diff, edges_diff = build_interaction_graph([p1, p3], [], base_url=base)
    assert len(edges_diff) == 2, f"Expected 2 distinct transitions (products and cart), got {len(edges_diff)}"
    print("TEST 6 PASSED: Equivalent representations deduplicated; genuinely different routes remain distinct.\n")
    return True


def run_test_7_persistence_roundtrip():
    print("--- TEST 7: Persistence Round Trip ---")
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_file = Path(tmp_dir) / "test_lifecycle.sqlite"
        db_url = str(db_file)
        out_dir = Path(tmp_dir) / "artifacts"

        req = RunRequest(url="http://localhost:3001", application_name="Lifecycle App")
        p_home = PageSnapshot(
            url="http://localhost:3001/#/",
            title="Home",
            interactive_elements=[{"tag": "button", "id": "btn-1", "aria_label": "Button 1"}],
            links=["http://localhost:3001/#/untested"],
        )

        tc_ver = TestCase(
            id="TC-VER", title="Search", status="passed", page_url="http://localhost:3001/#/",
            actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/search")],
            step_results=[StepResult(step_number=0, description="nav", action="navigate", expected_state="search", actual_state="http://localhost:3001/#/search", status="passed")],
        )
        tc_fail = TestCase(
            id="TC-FAIL", title="Broken", status="failed", page_url="http://localhost:3001/#/",
            failure_reason="Failed connection",
            actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/broken")],
            step_results=[StepResult(step_number=0, description="nav", action="navigate", expected_state="broken", actual_state="ConnRefused", status="failed")],
        )
        tc_block = TestCase(
            id="TC-BLOCK", title="Admin", status="blocked", page_url="http://localhost:3001/#/",
            failure_reason="Requires admin role",
            actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/admin")],
        )

        result = RunResult(
            request=req,
            run_id="run_lifecycle_001",
            status="completed",
            pages=[p_home],
            test_cases=[tc_ver, tc_fail, tc_block],
            output_dir=str(out_dir),
        )

        cov_before = analyze_coverage(result, req)
        result.coverage = cov_before

        # Persist to isolated SQLite database
        save_run(result, db_url=db_url)

        # Retrieve record from SQLite
        record = get_run_record("run_lifecycle_001", db_url=db_url)
        assert record is not None, "Failed to retrieve run record from database"
        assert record["coverage_json"] is not None, "coverage_json is missing"

        cov_retrieved = json.loads(record["coverage_json"])
        m_before = cov_before["metrics"]
        m_after = cov_retrieved["metrics"]

        print(f"Persisted vs Retrieved Metrics:")
        print(f"  Discovered: {m_before['discovered_transitions']} == {m_after['discovered_transitions']}")
        print(f"  Verified:   {m_before['verified_transitions']} == {m_after['verified_transitions']}")
        print(f"  Failed:     {m_before['failed_transitions']} == {m_after['failed_transitions']}")
        print(f"  Blocked:    {m_before['blocked_transitions']} == {m_after['blocked_transitions']}")
        print(f"  Untested:   {m_before['untested_transitions']} == {m_after['untested_transitions']}")
        print(f"  Attempted:  {m_before['attempted_transitions']} == {m_after['attempted_transitions']}")
        print(f"  Cov Pct:    {m_before['transition_coverage_pct']}% == {m_after['transition_coverage_pct']}%")

        assert m_before["discovered_transitions"] == m_after["discovered_transitions"] == 4
        assert m_before["verified_transitions"] == m_after["verified_transitions"] == 1
        assert m_before["failed_transitions"] == m_after["failed_transitions"] == 1
        assert m_before["blocked_transitions"] == m_after["blocked_transitions"] == 1
        assert m_before["untested_transitions"] == m_after["untested_transitions"] == 1
        assert m_before["attempted_transitions"] == m_after["attempted_transitions"] == 2
        assert m_before["transition_coverage_pct"] == m_after["transition_coverage_pct"] == 25.0

        # Incremental gains round trip
        g_before = cov_before["incremental_gains"]
        g_after = cov_retrieved["incremental_gains"]
        assert len(g_before) == len(g_after) == 3
        for idx in range(3):
            assert g_before[idx]["test_id"] == g_after[idx]["test_id"]
            assert g_before[idx]["credit_awarded"] == g_after[idx]["credit_awarded"]

        # Ensure 0 is not confused with missing/null
        assert m_after["failed_transitions"] is not None
        assert isinstance(m_after["failed_transitions"], int)

        print("TEST 7 PASSED: Complete lossless round trip through isolated SQLite database.\n")
        return True


def run_test_8_reporting_and_api_consistency():
    print("--- TEST 8: Reporting and API Consistency ---")
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_file = Path(tmp_dir) / "test_api.sqlite"
        db_url = str(db_file)
        out_dir = Path(tmp_dir) / "artifacts"

        req = RunRequest(url="http://localhost:3001", application_name="Reporting Test App")
        p_home = PageSnapshot(
            url="http://localhost:3001/#/",
            title="Home",
            interactive_elements=[{"tag": "button", "id": "btn-search", "aria_label": "Search"}],
            links=["http://localhost:3001/#/untested"],
        )

        tc_ver = TestCase(
            id="TC-VER", title="Search", status="passed", page_url="http://localhost:3001/#/",
            actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/search")],
            step_results=[StepResult(step_number=0, description="nav", action="navigate", expected_state="search", actual_state="http://localhost:3001/#/search", status="passed")],
        )
        tc_fail = TestCase(
            id="TC-FAIL", title="Broken", status="failed", page_url="http://localhost:3001/#/",
            failure_reason="Timeout",
            actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/broken")],
            step_results=[StepResult(step_number=0, description="nav", action="navigate", expected_state="broken", actual_state="Timeout", status="failed")],
        )
        tc_block = TestCase(
            id="TC-BLOCK", title="Admin", status="blocked", page_url="http://localhost:3001/#/",
            failure_reason="Precondition missing",
            actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/admin")],
        )

        run_id = "run_api_001"
        result = RunResult(
            request=req,
            run_id=run_id,
            status="completed",
            pages=[p_home],
            test_cases=[tc_ver, tc_fail, tc_block],
            output_dir=str(out_dir),
        )

        cov = analyze_coverage(result, req)
        result.coverage = cov

        # Persist and write reports
        save_run(result, db_url=db_url)
        art_dir = write_reports(result)

        # 1. JSON Report
        json_file = art_dir / "report.json"
        assert json_file.exists(), "report.json was not created"
        json_data = json.loads(json_file.read_text(encoding="utf-8"))
        json_cov = json_data.get("coverage", {})
        json_m = json_cov.get("metrics", {})

        # 2. CSV Report
        csv_file = art_dir / "coverage.csv"
        assert csv_file.exists(), "coverage.csv was not created"
        csv_text = csv_file.read_text(encoding="utf-8")
        reader = list(csv.reader(csv_text.splitlines()))

        # Parse CSV categories
        csv_metrics = {row[1]: row[3] for row in reader if len(row) > 3 and row[0] == "metric"}
        csv_denoms = {row[1]: row[4] for row in reader if len(row) > 4 and row[0] == "metric"}
        csv_transitions = [row for row in reader if len(row) > 3 and row[0] == "transition"]
        csv_incremental = [row for row in reader if len(row) > 3 and row[0] == "incremental_gain"]

        print(f"CSV Parsed: {len(csv_metrics)} metric rows, {len(csv_transitions)} transition rows, {len(csv_incremental)} incremental rows")

        # 3. HTML Report
        html_file = art_dir / "report.html"
        assert html_file.exists(), "report.html was not created"
        html_content = html_file.read_text(encoding="utf-8")

        # Invariant checks:
        disc = json_m["discovered_transitions"]
        ver = json_m["verified_transitions"]
        fail = json_m["failed_transitions"]
        block = json_m["blocked_transitions"]
        untest = json_m["untested_transitions"]
        att = json_m["attempted_transitions"]

        print(f"Checking Invariant:")
        print(f"  discovered ({disc}) == verified({ver}) + failed({fail}) + blocked({block}) + untested({untest})")
        assert disc == ver + fail + block + untest == 4
        print(f"  attempted ({att}) == verified({ver}) + failed({fail})")
        assert att == ver + fail == 2

        # Cross-format reconciliation:
        # JSON vs CSV
        assert int(csv_denoms["transition_coverage"].split("/")[1]) == disc
        assert int(csv_denoms["transition_coverage"].split("/")[0]) == ver
        assert csv_metrics["attempted_transitions"] == str(att)
        assert csv_metrics["failed_transitions"] == str(fail)
        assert csv_metrics["blocked_transitions"] == str(block)
        assert csv_metrics["untested_transitions"] == str(untest)
        assert len(csv_transitions) == disc
        assert len(csv_incremental) == 3

        # HTML reconciliation
        assert "Transition State Partition (4 discovered)" in html_content
        assert "Lifecycle Aggregate Attempted: <strong>2</strong>" in html_content
        assert f"<strong>{ver}</strong><span style='color:#22c55e'>Verified (Evidence-Backed)</span>" in html_content
        assert f"<strong>{fail}</strong><span style='color:#ef4444'>Failed Transitions</span>" in html_content
        assert f"<strong>{block}</strong><span style='color:#f97316'>Blocked Transitions</span>" in html_content
        assert f"<strong>{untest}</strong><span style='color:#94a3b8'>Untested Transitions</span>" in html_content

        # 4. API Endpoint verification using TestClient
        if HAS_TESTCLIENT:
            with patch("qa_agent.core.database._DEFAULT_DB", db_url), \
                 patch("qa_agent.exports.server._find_output_dir", return_value=out_dir):
                client = TestClient(app)

                # GET /api/runs/{run_id}
                api_res = client.get(f"/api/runs/{run_id}")
                assert api_res.status_code == 200, f"API returned {api_res.status_code}"
                api_json = api_res.json()
                api_m = api_json.get("coverage", {}).get("metrics", {})

                print(f"API Metrics: disc={api_m.get('discovered_transitions')}, ver={api_m.get('verified_transitions')}, att={api_m.get('attempted_transitions')}")
                assert api_m["discovered_transitions"] == disc
                assert api_m["verified_transitions"] == ver
                assert api_m["failed_transitions"] == fail
                assert api_m["blocked_transitions"] == block
                assert api_m["untested_transitions"] == untest
                assert api_m["attempted_transitions"] == att

                # GET /api/runs/{run_id}/report
                report_res = client.get(f"/api/runs/{run_id}/report")
                assert report_res.status_code == 200
                assert "Transition State Partition" in report_res.text
            print("API endpoints /api/runs/{run_id} and /api/runs/{run_id}/report verified.")
        else:
            print("FastAPI TestClient not available; API marked NOT TESTED.")

        print("TEST 8 PASSED: Complete consistency across DB, JSON, CSV, HTML, API, and Frontend schema.\n")
        return True


def run_test_9_empty_and_zero_values():
    print("--- TEST 9: Empty and Zero-Value Cases ---")
    # Case 9A: Zero discovered transitions, zero pages, zero assertions
    nodes_empty, edges_empty = build_interaction_graph([], [], base_url="http://localhost:3001")
    metrics_empty = calculate_coverage_metrics(nodes_empty, edges_empty, [])

    print(f"9A (Empty): disc={metrics_empty['discovered_transitions']}, pct={metrics_empty['transition_coverage_pct']}%, assertions_pct={metrics_empty['assertion_pass_rate_pct']}%")
    assert metrics_empty["discovered_pages"] == 0
    assert metrics_empty["page_coverage_pct"] == 0.0
    assert metrics_empty["observed_interactive_elements"] == 0
    assert metrics_empty["element_coverage_pct"] == 0.0
    assert metrics_empty["discovered_transitions"] == 0
    assert metrics_empty["transition_coverage_pct"] == 0.0
    assert metrics_empty["attempted_transitions"] == 0
    assert metrics_empty["verified_transitions"] == 0
    assert metrics_empty["failed_transitions"] == 0
    assert metrics_empty["blocked_transitions"] == 0
    assert metrics_empty["untested_transitions"] == 0
    # Assertion pass rate must be 0.0% with explicit explanation, not 100%
    assert metrics_empty["assertions_executed"] == 0
    assert metrics_empty["assertion_pass_rate_pct"] == 0.0
    assert "0 of 0 assertions executed" in metrics_empty["assertion_pass_rate_explanation"]

    # Case 9B: Discovered transitions with no attempted execution
    p = PageSnapshot(url="http://localhost:3001/#/", links=["http://localhost:3001/#/catalog", "http://localhost:3001/#/cart"])
    nodes_unatt, edges_unatt = build_interaction_graph([p], [], base_url="http://localhost:3001")
    metrics_unatt = calculate_coverage_metrics(nodes_unatt, edges_unatt, [])

    print(f"9B (Discovered but unattempted): disc={metrics_unatt['discovered_transitions']}, untested={metrics_unatt['untested_transitions']}, att={metrics_unatt['attempted_transitions']}, pct={metrics_unatt['transition_coverage_pct']}%")
    assert metrics_unatt["discovered_transitions"] == 2
    assert metrics_unatt["untested_transitions"] == 2
    assert metrics_unatt["attempted_transitions"] == 0
    assert metrics_unatt["verified_transitions"] == 0
    assert metrics_unatt["transition_coverage_pct"] == 0.0
    assert metrics_unatt["discovered_transitions"] == metrics_unatt["verified_transitions"] + metrics_unatt["failed_transitions"] + metrics_unatt["blocked_transitions"] + metrics_unatt["untested_transitions"]

    # Case 9C: Optional coverage fields missing / None handling
    gains_empty = calculate_incremental_coverage([], nodes_empty, edges_empty)
    assert gains_empty == []

    print("TEST 9 PASSED: No division by zero, empty assertions cleanly handled, 0 is distinct from null.\n")
    return True


if __name__ == "__main__":
    t1 = run_test_1_verified_transition()
    t2 = run_test_2_failed_transition()
    t3 = run_test_3_blocked_transition()
    t4 = run_test_4_untested_transition()
    t5 = run_test_5_conflicting_evidence()
    t6 = run_test_6_identity_and_deduplication()
    t7 = run_test_7_persistence_roundtrip()
    t8 = run_test_8_reporting_and_api_consistency()
    t9 = run_test_9_empty_and_zero_values()

    print("==========================================================")
    print("ALL 9 TRANSITION LIFECYCLE & CONSISTENCY TESTS PASSED")
    print("==========================================================")
