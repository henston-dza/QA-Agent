"""Focused verification for Phase 5.1 Incremental Coverage Gain Accuracy.

Verifies:
TEST 1: First-time coverage
TEST 2: Duplicate execution
TEST 3: Partial novelty
TEST 4: Failed execution
TEST 5: Duplicate identity
TEST 6: Repeatability
"""
from __future__ import annotations

import json
from qa_agent.core.models import (
    AssertionResult,
    FunctionalAction,
    PageSnapshot,
    StepResult,
    TestCase,
)
from qa_agent.logic.coverage import (
    build_interaction_graph,
    calculate_coverage_metrics,
    calculate_incremental_coverage,
    extract_stable_element_id,
)


def run_test_1():
    print("--- RUNNING TEST 1: First-time coverage ---")
    # Baseline with one discovered route, one observed interactive element, and one discovered transition, all uncovered
    p_base = PageSnapshot(
        url="http://localhost:3001/#/",
        title="OWASP Juice Shop",
        interactive_elements=[
            {"tag": "button", "id": "search-btn", "aria_label": "Search", "text": "Search"},
        ],
        links=["http://localhost:3001/#/search"],
    )

    tc1 = TestCase(
        id="TC-001",
        title="Search Workflow",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[
            FunctionalAction(action="click", selector="#search-btn"),
            FunctionalAction(action="navigate", selector="http://localhost:3001/#/search"),
        ],
        step_results=[
            StepResult(step_number=0, description="click search", action="click", expected_state="clicked", actual_state="clicked", status="passed"),
            StepResult(step_number=1, description="navigate search", action="navigate", expected_state="search", actual_state="http://localhost:3001/#/search", status="passed"),
        ],
    )

    nodes, edges = build_interaction_graph([p_base], [tc1], base_url="http://localhost:3001")
    gains = calculate_incremental_coverage([tc1], nodes, edges)

    assert len(gains) == 1, f"Expected 1 gain record, got {len(gains)}"
    rec = gains[0]

    # Verify newly covered entities receive credit
    print(f"Record: test_id={rec['test_id']}, credit_awarded={rec['credit_awarded']}")
    print(f"New pages: {rec['newly_visited_pages']}")
    print(f"New elements: {rec['newly_exercised_elements']}")
    print(f"New transitions: {rec['newly_verified_transitions']}")

    assert rec["credit_awarded"] is True, "Expected credit_awarded=True"
    assert len(rec["newly_exercised_elements"]) == 1, f"Expected 1 new element, got {len(rec['newly_exercised_elements'])}"
    assert any("search-btn" in el for el in rec["newly_exercised_elements"]), "Expected search-btn to be credited"
    assert len(rec["newly_verified_transitions"]) == 1, f"Expected 1 new transition, got {len(rec['newly_verified_transitions'])}"
    assert any("search" in t for t in rec["newly_verified_transitions"]), "Expected search transition to be credited"
    print("TEST 1 PASSED: Newly covered entities received credit exactly once.\n")
    return True


def run_test_2():
    print("--- RUNNING TEST 2: Duplicate execution ---")
    p_base = PageSnapshot(
        url="http://localhost:3001/#/",
        title="OWASP Juice Shop",
        interactive_elements=[
            {"tag": "button", "id": "search-btn", "aria_label": "Search", "text": "Search"},
        ],
        links=["http://localhost:3001/#/search"],
    )

    tc1 = TestCase(
        id="TC-001",
        title="Search Workflow",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[
            FunctionalAction(action="click", selector="#search-btn"),
            FunctionalAction(action="navigate", selector="http://localhost:3001/#/search"),
        ],
        step_results=[
            StepResult(step_number=0, description="click search", action="click", expected_state="clicked", actual_state="clicked", status="passed"),
            StepResult(step_number=1, description="navigate search", action="navigate", expected_state="search", actual_state="http://localhost:3001/#/search", status="passed"),
        ],
    )

    # Identical repeated execution
    tc1_dup = TestCase(
        id="TC-001-DUP",
        title="Search Workflow Duplicate",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[
            FunctionalAction(action="click", selector="#search-btn"),
            FunctionalAction(action="navigate", selector="http://localhost:3001/#/search"),
        ],
        step_results=[
            StepResult(step_number=0, description="click search", action="click", expected_state="clicked", actual_state="clicked", status="passed"),
            StepResult(step_number=1, description="navigate search", action="navigate", expected_state="search", actual_state="http://localhost:3001/#/search", status="passed"),
        ],
    )

    nodes, edges = build_interaction_graph([p_base], [tc1, tc1_dup], base_url="http://localhost:3001")
    gains = calculate_incremental_coverage([tc1, tc1_dup], nodes, edges)

    assert len(gains) == 2, f"Expected 2 gain records, got {len(gains)}"
    first, second = gains[0], gains[1]

    print(f"First run: credit_awarded={first['credit_awarded']}, elements={len(first['newly_exercised_elements'])}, transitions={len(first['newly_verified_transitions'])}")
    print(f"Second run: credit_awarded={second['credit_awarded']}, elements={len(second['newly_exercised_elements'])}, transitions={len(second['newly_verified_transitions'])}, summary='{second['credit_summary']}'")

    assert first["credit_awarded"] is True
    assert second["credit_awarded"] is False
    assert len(second["newly_exercised_elements"]) == 0
    assert len(second["newly_verified_transitions"]) == 0
    assert len(second["newly_visited_pages"]) == 0
    assert second["is_duplicate"] is True
    print("TEST 2 PASSED: Second equivalent execution received zero incremental coverage.\n")
    return True


def run_test_3():
    print("--- RUNNING TEST 3: Partial novelty ---")
    p_base = PageSnapshot(
        url="http://localhost:3001/#/",
        title="OWASP Juice Shop",
        interactive_elements=[
            {"tag": "button", "id": "search-btn", "aria_label": "Search", "text": "Search"},
            {"tag": "button", "id": "login-btn", "aria_label": "Login", "text": "Login"},
        ],
    )

    # TC1 covers search-btn
    tc1 = TestCase(
        id="TC-001",
        title="Search Workflow",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[FunctionalAction(action="click", selector="#search-btn")],
        step_results=[StepResult(step_number=0, description="click search", action="click", expected_state="clicked", actual_state="clicked", status="passed")],
    )

    # TC2 covers search-btn (already covered) AND login-btn (genuinely new)
    tc2 = TestCase(
        id="TC-002",
        title="Search and Login Workflow",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[
            FunctionalAction(action="click", selector="#search-btn"),
            FunctionalAction(action="click", selector="#login-btn"),
        ],
        step_results=[
            StepResult(step_number=0, description="click search", action="click", expected_state="clicked", actual_state="clicked", status="passed"),
            StepResult(step_number=1, description="click login", action="click", expected_state="clicked", actual_state="clicked", status="passed"),
        ],
    )

    nodes, edges = build_interaction_graph([p_base], [tc1, tc2], base_url="http://localhost:3001")
    gains = calculate_incremental_coverage([tc1, tc2], nodes, edges)

    assert len(gains) == 2
    tc2_gain = gains[1]

    print(f"TC2 newly exercised elements: {tc2_gain['newly_exercised_elements']}")
    print(f"TC2 credit_summary: '{tc2_gain['credit_summary']}'")

    assert tc2_gain["credit_awarded"] is True
    assert len(tc2_gain["newly_exercised_elements"]) == 1
    assert any("login-btn" in el for el in tc2_gain["newly_exercised_elements"])
    assert not any("search-btn" in el for el in tc2_gain["newly_exercised_elements"])
    print("TEST 3 PASSED: Only the genuinely new element received incremental credit.\n")
    return True


def run_test_4():
    print("--- RUNNING TEST 4: Failed execution ---")
    p_base = PageSnapshot(
        url="http://localhost:3001/#/",
        title="OWASP Juice Shop",
        links=["http://localhost:3001/#/broken"],
    )

    # Case 4A: With baseline page already visited by TC_BASE
    tc_base = TestCase(
        id="TC-BASE",
        title="Base Visit",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[],
    )
    tc_fail = TestCase(
        id="TC-FAIL",
        title="Broken Navigation Attempt",
        status="failed",
        page_url="http://localhost:3001/#/",
        failure_reason="Navigation timed out after 5000ms",
        actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/broken")],
        step_results=[
            StepResult(step_number=0, description="navigate broken", action="navigate", expected_state="broken", actual_state="TimeoutError", status="failed"),
        ],
    )

    nodes, edges = build_interaction_graph([p_base], [tc_base, tc_fail], base_url="http://localhost:3001")
    gains = calculate_incremental_coverage([tc_base, tc_fail], nodes, edges)
    metrics = calculate_coverage_metrics(nodes, edges, [tc_base, tc_fail])

    print(f"Broken edge status: {edges.get('http://localhost:3001/#/->http://localhost:3001/#/broken:navigate:http://localhost:3001/#/broken', edges.get(list(edges.keys())[0])).status}")
    print(f"Metrics verified_transitions: {metrics['verified_transitions']}, failed_transitions: {metrics['failed_transitions']}")
    fail_gain = gains[1]
    print(f"TC-FAIL incremental gain: newly_verified_transitions={fail_gain['newly_verified_transitions']}, credit_awarded={fail_gain['credit_awarded']}, summary='{fail_gain['credit_summary']}'")

    assert metrics["verified_transitions"] == 0, "Failed attempt must not be in verified_transitions"
    assert metrics["failed_transitions"] == 1, "Failed attempt must be in failed_transitions"
    assert len(fail_gain["newly_verified_transitions"]) == 0, "Failed attempt must not receive verified transition credit"
    assert fail_gain["credit_awarded"] is False, "Failed attempt on visited route must receive credit_awarded=False"
    print("TEST 4 PASSED: Attempted actions with failed outcomes did not receive verified-transition credit.\n")
    return True


def run_test_5():
    print("--- RUNNING TEST 5: Duplicate identity ---")
    # Multiple snapshots or duplicate interactive elements with same logical identity
    p_with_dups = PageSnapshot(
        url="http://localhost:3001/#/",
        title="OWASP Juice Shop",
        interactive_elements=[
            {"tag": "button", "id": "submit-order", "aria_label": "Submit", "text": "Submit"},
            {"tag": "button", "id": "submit-order", "aria_label": "Submit", "text": "Submit"},  # Duplicate DOM occurrence
        ],
    )

    tc = TestCase(
        id="TC-SUBMIT",
        title="Submit Order Test",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[FunctionalAction(action="click", selector="#submit-order")],
        step_results=[StepResult(step_number=0, description="click submit", action="click", expected_state="clicked", actual_state="clicked", status="passed")],
    )

    nodes, edges = build_interaction_graph([p_with_dups], [tc], base_url="http://localhost:3001")
    node_elements = nodes["http://localhost:3001/#/"].interactive_elements

    metrics = calculate_coverage_metrics(nodes, edges, [tc])
    gains = calculate_incremental_coverage([tc], nodes, edges)

    print(f"Total elements on node after deduplication: {len(node_elements)}")
    print(f"Metrics observed: {metrics['observed_interactive_elements']}, exercised: {metrics['exercised_interactive_elements']}")
    print(f"Element coverage pct: {metrics['element_coverage_pct']}%")
    print(f"Incremental new elements credited: {len(gains[0]['newly_exercised_elements'])}")

    assert len(node_elements) == 1, f"Expected 1 unique element on node, found {len(node_elements)}"
    assert metrics["observed_interactive_elements"] == 1, f"Expected 1 observed element, got {metrics['observed_interactive_elements']}"
    assert metrics["exercised_interactive_elements"] == 1, f"Expected 1 exercised element, got {metrics['exercised_interactive_elements']}"
    assert metrics["element_coverage_pct"] == 100.0, f"Expected 100.0%, got {metrics['element_coverage_pct']}%"
    assert len(gains[0]["newly_exercised_elements"]) == 1, f"Expected 1 credited element, got {len(gains[0]['newly_exercised_elements'])}"
    print("TEST 5 PASSED: Duplicate identity prevented artificial inflation; counted exactly once.\n")
    return True


def run_test_6():
    print("--- RUNNING TEST 6: Repeatability ---")
    p_base = PageSnapshot(
        url="http://localhost:3001/#/",
        title="OWASP Juice Shop",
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

    tc2 = TestCase(
        id="TC-002",
        title="Login Click",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[FunctionalAction(action="click", selector="#login-btn")],
        step_results=[StepResult(step_number=0, description="click", action="click", expected_state="clicked", actual_state="clicked", status="passed")],
    )

    # Run 1
    nodes1, edges1 = build_interaction_graph([p_base], [tc1, tc2], base_url="http://localhost:3001")
    metrics1 = calculate_coverage_metrics(nodes1, edges1, [tc1, tc2])
    gains1 = calculate_incremental_coverage([tc1, tc2], nodes1, edges1)

    # Run 2 from equivalent initial state
    nodes2, edges2 = build_interaction_graph([p_base], [tc1, tc2], base_url="http://localhost:3001")
    metrics2 = calculate_coverage_metrics(nodes2, edges2, [tc1, tc2])
    gains2 = calculate_incremental_coverage([tc1, tc2], nodes2, edges2)

    # Serialization check
    json_metrics1 = json.dumps(metrics1, sort_keys=True, default=str)
    json_metrics2 = json.dumps(metrics2, sort_keys=True, default=str)
    json_gains1 = json.dumps(gains1, sort_keys=True, default=str)
    json_gains2 = json.dumps(gains2, sort_keys=True, default=str)

    assert json_metrics1 == json_metrics2, "Metrics were not deterministic across runs"
    assert json_gains1 == json_gains2, "Incremental gains were not deterministic across runs"

    print(f"Run 1 metrics: pages={metrics1['page_coverage_pct']}%, elements={metrics1['element_coverage_pct']}%, transitions={metrics1['transition_coverage_pct']}%")
    print(f"Run 2 metrics: pages={metrics2['page_coverage_pct']}%, elements={metrics2['element_coverage_pct']}%, transitions={metrics2['transition_coverage_pct']}%")
    print(f"Run 1 gains count: {len(gains1)}, Run 2 gains count: {len(gains2)}")
    print("TEST 6 PASSED: Deterministic repeatable calculations confirmed across runs.\n")
    return True


if __name__ == "__main__":
    t1 = run_test_1()
    t2 = run_test_2()
    t3 = run_test_3()
    t4 = run_test_4()
    t5 = run_test_5()
    t6 = run_test_6()
    print("==================================================")
    print("ALL 6 INCREMENTAL COVERAGE TESTS EXECUTED AND PASSED")
    print("==================================================")
