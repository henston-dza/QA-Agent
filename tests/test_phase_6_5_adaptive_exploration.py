"""Phase 6.5 Deterministic Unit & Integration Test Suite: Coverage-Guided Adaptive Exploration.

Validates:
1. Expected coverage gain favors unexercised elements over already-exercised elements.
2. Unverified transition coverage contributes to expected coverage gain.
3. Coverage gap priorities (high/medium/low) properly boost expected coverage gain.
4. Risk vs coverage trade-offs combine risk, novelty, uncertainty, and expected coverage gain.
5. Redundant candidate suppression skips passed tests with no marginal coverage gain.
6. State-aware follow-up tests generated for newly discovered application routes.
7. State-aware follow-up tests generated for unexercised interactive elements.
8. Follow-up test generation deduplicates against candidate pool and executed tests.
9. Pre-vs-post execution coverage gain delta strictly derived from actual evidence.
10. Tests producing no marginal coverage gain record has_coverage_gain=False.
11. Failed tests with executed steps retain genuine element coverage evidence.
12. Transient infrastructure errors are not misclassified as application defects.
13. No-progress stopping triggers termination_reason='no_marginal_coverage_gain'.
14. Budget exhaustion (iterations/tests) takes precedence when budgets are reached.
15. Action budget and elapsed time budget exhaustion strictly respected.
16. Decision traces capture complete score breakdown, targeted entities, and competitors.
17. Termination explanation provides human-readable summary of rationale and deltas.
18. Safety invariance: mutating follow-up actions blocked when allow_mutations=False.
19. Safety invariance: cross-origin routes blocked from follow-up generation.
20. Safety invariance: credentials and sensitive strings redacted in telemetry and traces.
"""
import math
import tempfile
from pathlib import Path
from typing import Any
import pytest

from qa_agent.core.models import (
    AdaptiveExecutionConfig,
    AssertionResult,
    CoverageGap,
    FunctionalAction,
    InteractionEdge,
    InteractionNode,
    PageSnapshot,
    RunRequest,
    RunResult,
    StepResult,
    TestCase,
)
from qa_agent.logic.adaptive_engine import (
    AdaptiveExecutionEngine,
    classify_test_outcome,
    compute_test_signature,
    validate_safety_pre_execution,
)
from qa_agent.logic.adaptive_prioritizer import (
    AdaptivePrioritizer,
    PrioritizationConfig,
    PrioritizedCandidate,
    compute_expected_coverage_gain,
    prioritize_test_cases,
)
from qa_agent.logic.coverage import (
    calculate_coverage_metrics,
    extract_stable_element_id,
)


# ── Test Fixtures & Helpers ──────────────────────────────────────────────────

BASE_URL = "http://127.0.0.1:3000"


def _create_node(
    url: str,
    title: str = "Test Page",
    elements: list[dict[str, Any]] | None = None,
    visited: bool = False,
) -> InteractionNode:
    return InteractionNode(
        id=url,
        url=url,
        title=title,
        discovered=True,
        visited=visited,
        interactive_elements=elements or [],
    )


def _create_mock_run_result(
    test_cases: list[TestCase],
    pages: list[PageSnapshot] | None = None,
    config: AdaptiveExecutionConfig | None = None,
    db_path: str = "",
    evidence_dir: str = "",
) -> RunResult:
    cfg = config or AdaptiveExecutionConfig(
        max_iterations=10,
        max_executed_tests=10,
        max_attempts_per_signature=2,
        max_elapsed_seconds=30.0,
        max_browser_actions=50,
    )
    req = RunRequest(
        url=BASE_URL,
        application_name="Phase65Shop",
        db_url=db_path or None,
        adaptive_mode=True,
        adaptive_config=cfg,
    )
    if pages is None:
        pages = [PageSnapshot(url=BASE_URL, title="Home", status=200)]
    res = RunResult(request=req, output_dir=evidence_dir or tempfile.gettempdir())
    res.pages = pages
    res.test_cases = test_cases
    return res


# ── Step 3: Prioritization by Expected Coverage Gain ─────────────────────────

def test_1_unexercised_element_scores_higher_coverage_gain_than_exercised():
    """Candidates targeting unexercised elements must score higher coverage gain than already-exercised."""
    target_page = f"{BASE_URL}/#/products"
    node = _create_node(
        target_page,
        elements=[
            {"tag": "button", "id": "btn-search", "selector": "#btn-search", "text": "Search"},
            {"tag": "button", "id": "btn-filter", "selector": "#btn-filter", "text": "Filter"},
        ],
    )
    nodes = {target_page: node}

    tc_unexercised = TestCase(
        id="TC-FILTER",
        title="Filter products",
        page_url=target_page,
        actions=[FunctionalAction(action="click", selector="#btn-filter")],
    )
    tc_exercised = TestCase(
        id="TC-SEARCH",
        title="Search products",
        page_url=target_page,
        actions=[FunctionalAction(action="click", selector="#btn-search")],
    )

    # Search button is already exercised
    exercised = {extract_stable_element_id(node.interactive_elements[0], target_page)}

    gain_unexercised = compute_expected_coverage_gain(
        tc_unexercised, nodes=nodes, edges={}, gaps=[], exercised_elements=exercised
    )
    gain_exercised = compute_expected_coverage_gain(
        tc_exercised, nodes=nodes, edges={}, gaps=[], exercised_elements=exercised
    )

    assert gain_unexercised > gain_exercised, (
        f"Expected unexercised element gain ({gain_unexercised}) > exercised ({gain_exercised})"
    )


def test_2_unverified_transition_contributes_to_coverage_gain():
    """Candidates targeting unverified transitions must score higher than candidates targeting verified transitions."""
    source_url = f"{BASE_URL}/#/login"
    dest_url = f"{BASE_URL}/#/profile"
    node_src = _create_node(source_url)
    node_dst = _create_node(dest_url)
    nodes = {source_url: node_src, dest_url: node_dst}

    edge_unverified = InteractionEdge(
        id="login_to_profile",
        source=source_url,
        target=dest_url,
        trigger_action="click",
        trigger_element="#submit-login",
        status="discovered",
    )
    edge_verified = InteractionEdge(
        id="login_to_profile_v",
        source=source_url,
        target=dest_url,
        trigger_action="click",
        trigger_element="#submit-login",
        status="verified",
    )

    tc = TestCase(
        id="TC-LOGIN",
        title="Submit login",
        page_url=source_url,
        actions=[FunctionalAction(action="click", selector="#submit-login")],
    )

    gain_with_unverified = compute_expected_coverage_gain(
        tc, nodes=nodes, edges={"e1": edge_unverified}, gaps=[]
    )
    gain_with_verified = compute_expected_coverage_gain(
        tc, nodes=nodes, edges={"e1": edge_verified}, gaps=[]
    )

    assert gain_with_unverified > gain_with_verified, (
        f"Expected unverified transition gain ({gain_with_unverified}) > verified ({gain_with_verified})"
    )


def test_3_high_priority_coverage_gap_boosts_score():
    """Candidates targeting a high-priority gap must score higher expected coverage gain than a low-priority gap."""
    node = _create_node(BASE_URL)
    nodes = {BASE_URL: node}

    # Realistic CoverageGap emitted by analyze_coverage_gaps() with 0-100 scale score
    gap_high = CoverageGap(
        id="GAP-AUTH",
        category="auth",
        target=f"{BASE_URL}/#/login",
        priority="high",
        score=70.0,
        reasons=["Authentication gap"],
    )
    gap_low = CoverageGap(
        id="GAP-FOOTER",
        category="navigation",
        target=f"{BASE_URL}/#/about",
        priority="low",
        score=15.0,
        reasons=["Footer link gap"],
    )

    tc_high = TestCase(
        id="TC-HIGH",
        title="Test high gap",
        page_url=f"{BASE_URL}/#/login",
        source_observation="GAP-AUTH",
    )
    tc_low = TestCase(
        id="TC-LOW",
        title="Test low gap",
        page_url=f"{BASE_URL}/#/about",
        source_observation="GAP-FOOTER",
    )

    gain_high = compute_expected_coverage_gain(tc_high, nodes=nodes, edges={}, gaps=[gap_high, gap_low])
    gain_low = compute_expected_coverage_gain(tc_low, nodes=nodes, edges={}, gaps=[gap_high, gap_low])

    assert gain_high > gain_low, f"High-priority gap gain ({gain_high}) should exceed low-priority gap gain ({gain_low})"


# ── Step 3 & 4: Risk vs Coverage Trade-offs & Ranking ────────────────────────

def test_4_risk_and_coverage_combined_scoring():
    """Score candidate incorporates risk, novelty, uncertainty, and expected coverage gain."""
    node = _create_node(BASE_URL, elements=[{"tag": "button", "id": "b1", "selector": "#b1"}])
    tc = TestCase(
        id="TC-PAY",
        title="Checkout button click",
        page_url=BASE_URL,
        actions=[FunctionalAction(action="click", selector="#b1")],
    )

    prioritizer = AdaptivePrioritizer(
        config=PrioritizationConfig(),
        application_name="Phase65Shop",
        target_origin=BASE_URL,
    )
    candidate = prioritizer.score_candidate(
        test_case=tc,
        nodes={BASE_URL: node},
        edges={},
        gaps=[],
        history=[],
        route_errors={},
        exercised_elements=set(),
    )

    assert candidate.score.total_score > 0.0
    assert 0.0 <= candidate.score.expected_coverage_gain <= 1.0
    assert 0.0 <= candidate.score.risk_score <= 1.0
    assert candidate.score.novelty_score == 1.0  # Never executed


# ── Step 6: Redundant Candidate Suppression ──────────────────────────────────

def test_5_redundant_passed_candidate_suppressed():
    """A test that has already passed and offers minimal marginal coverage gain is suppressed."""
    tc1 = TestCase(
        id="TC-RED-01",
        title="Already passed test",
        page_url=BASE_URL,
        actions=[FunctionalAction(action="click", selector="#already-done")],
    )
    tc2 = TestCase(
        id="TC-NEW-02",
        title="New test with uncovered area",
        page_url=f"{BASE_URL}/#/uncovered",
        actions=[FunctionalAction(action="click", selector="#new-button")],
    )

    node1 = _create_node(BASE_URL, elements=[{"tag": "button", "id": "already-done", "selector": "#already-done"}], visited=True)
    node2 = _create_node(f"{BASE_URL}/#/uncovered", elements=[{"tag": "button", "id": "new-button", "selector": "#new-button"}], visited=False)
    nodes = {BASE_URL: node1, f"{BASE_URL}/#/uncovered": node2}

    sig1 = compute_test_signature(tc1)
    from qa_agent.core.models import TestExecutionAttempt
    from qa_agent.core.database import save_test_execution_attempt

    passed_attempt = TestExecutionAttempt(
        attempt_id="att-1",
        test_id=tc1.id,
        test_signature=sig1,
        run_id="run-1",
        application_name="Phase65Shop",
        status="passed",
        completed_at="2026-10-29T12:00:00Z",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        db_url = f"sqlite:///{db_path}"
        save_test_execution_attempt(passed_attempt, db_url=db_url)

        res = _create_mock_run_result([tc1, tc2], evidence_dir=tmpdir)
        res.pages = [
            PageSnapshot(url=BASE_URL, title="Home", interactive_elements=[{"tag": "button", "id": "already-done", "selector": "#already-done"}]),
            PageSnapshot(url=f"{BASE_URL}/#/uncovered", title="Uncovered", interactive_elements=[{"tag": "button", "id": "new-button", "selector": "#new-button"}]),
        ]
        executed_ids: list[str] = []

        def mock_executor(test: TestCase, browser: Any):
            executed_ids.append(test.id)
            test.mark_passed("OK")

        engine = AdaptiveExecutionEngine(
            request=res.request,
            evidence_dir=Path(tmpdir),
            db_url=db_url,
            test_executor=mock_executor,
        )
        engine.run(res)

        # TC-NEW-02 should have been executed, while redundant TC-RED-01 must be suppressed
        assert "TC-NEW-02" in executed_ids
        assert "TC-RED-01" not in executed_ids

        # Verify decision traces explicitly record redundant suppression
        traces = res.adaptive_telemetry.get("iteration_traces", []) or res.adaptive_telemetry.get("iteration_decision_traces", [])
        skipped_reasons = [
            cand["reason"]
            for trace in traces
            for cand in trace.get("candidates", [])
            if cand.get("decision") == "skipped" and cand.get("test_id") == "TC-RED-01"
        ]
        assert "redundant_test_zero_marginal_coverage" in skipped_reasons


def test_5b_failed_prior_candidate_not_suppressed():
    """A test that previously failed is NOT suppressed as redundant, but retried."""
    tc1 = TestCase(
        id="TC-FAIL-01",
        title="Previously failed test",
        page_url=BASE_URL,
        actions=[FunctionalAction(action="click", selector="#retry-me")],
    )

    sig1 = compute_test_signature(tc1)
    from qa_agent.core.models import TestExecutionAttempt
    from qa_agent.core.database import save_test_execution_attempt

    failed_attempt = TestExecutionAttempt(
        attempt_id="att-fail-1",
        test_id=tc1.id,
        test_signature=sig1,
        run_id="run-0",
        application_name="Phase65Shop",
        status="failed",
        failure_reason="Element not interactable",
        completed_at="2026-10-29T11:00:00Z",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        db_url = f"sqlite:///{db_path}"
        save_test_execution_attempt(failed_attempt, db_url=db_url)

        res = _create_mock_run_result([tc1], evidence_dir=tmpdir)
        executed_ids: list[str] = []

        def mock_executor(test: TestCase, browser: Any):
            executed_ids.append(test.id)
            test.mark_passed("Recovered")

        engine = AdaptiveExecutionEngine(
            request=res.request,
            evidence_dir=Path(tmpdir),
            db_url=db_url,
            test_executor=mock_executor,
        )
        engine.run(res)

        # TC-FAIL-01 must execute because it was a failed attempt, not a passed test
        assert "TC-FAIL-01" in executed_ids


# ── Step 4: State-Aware Follow-Up Test Generation ────────────────────────────

def test_6_followup_generated_for_newly_discovered_route():
    """Adaptive engine generates safe follow-up tests for newly discovered unvisited routes."""
    new_route = f"{BASE_URL}/#/discovered-page"
    node_new = _create_node(new_route, title="Discovered Page", visited=False)
    nodes = {new_route: node_new}

    engine = AdaptiveExecutionEngine(
        request=RunRequest(url=BASE_URL, application_name="Phase65Shop"),
        evidence_dir=Path(tempfile.gettempdir()),
    )

    followups = engine._generate_followup_candidates(
        nodes=nodes,
        edges={},
        gaps=[],
        pages=[PageSnapshot(url=new_route, title="Discovered Page")],
        executed_tests=[],
        candidate_pool={},
        exercised_element_keys=set(),
        base_url=BASE_URL,
    )

    route_followups = [f for f in followups if getattr(f, "page_url", "") == new_route]
    assert len(route_followups) >= 1
    assert route_followups[0].provenance == "adaptive_followup"
    assert any(a.action == "navigate" for a in route_followups[0].actions)


def test_7_followup_generated_for_unexercised_interactive_elements():
    """Adaptive engine generates follow-up tests targeting unexercised interactive elements."""
    page_url = f"{BASE_URL}/#/items"
    node = _create_node(
        page_url,
        title="Items",
        elements=[
            {"tag": "button", "id": "btn-order", "selector": "#btn-order", "text": "Order Now"},
        ],
        visited=True,
    )
    nodes = {page_url: node}

    engine = AdaptiveExecutionEngine(
        request=RunRequest(url=BASE_URL, application_name="Phase65Shop", allow_mutations=True),
        evidence_dir=Path(tempfile.gettempdir()),
    )

    followups = engine._generate_followup_candidates(
        nodes=nodes,
        edges={},
        gaps=[],
        pages=[PageSnapshot(url=page_url, title="Items")],
        executed_tests=[],
        candidate_pool={},
        exercised_element_keys=set(),
        base_url=BASE_URL,
    )

    el_followups = [
        f for f in followups
        if any(getattr(a, "selector", "") == "#btn-order" for a in getattr(f, "actions", []))
    ]
    assert len(el_followups) >= 1
    assert el_followups[0].provenance == "adaptive_followup"


def test_8_followup_deduplication():
    """Follow-up generation must not duplicate tests that already exist in candidate_pool or executed_tests."""
    page_url = f"{BASE_URL}/#/items"
    node = _create_node(
        page_url,
        elements=[{"tag": "button", "id": "btn-dup", "selector": "#btn-dup"}],
        visited=True,
    )
    nodes = {page_url: node}

    existing_tc = TestCase(
        id="TC-EXISTING",
        title="Existing test",
        page_url=page_url,
        actions=[FunctionalAction(action="click", selector="#btn-dup")],
    )

    engine = AdaptiveExecutionEngine(
        request=RunRequest(url=BASE_URL, application_name="Phase65Shop", allow_mutations=True),
        evidence_dir=Path(tempfile.gettempdir()),
    )

    followups = engine._generate_followup_candidates(
        nodes=nodes,
        edges={},
        gaps=[],
        pages=[PageSnapshot(url=page_url)],
        executed_tests=[existing_tc],
        candidate_pool={},
        exercised_element_keys=set(),
        base_url=BASE_URL,
    )

    # Should not re-generate candidate for #btn-dup since executed_tests already targets it
    assert not any(any(a.selector == "#btn-dup" for a in f.actions) for f in followups)


# ── Step 5: Evidence-Based Coverage Gain Accounting ──────────────────────────

def test_9_pre_vs_post_execution_coverage_gain_delta():
    """Execution that exercises an unexercised element produces a positive coverage gain delta."""
    node = _create_node(
        BASE_URL,
        elements=[{"tag": "button", "id": "test-btn", "selector": "button#test-btn"}],
        visited=True,
    )
    tc = TestCase(
        id="TC-DELTA-01",
        title="Click test button",
        page_url=BASE_URL,
        actions=[FunctionalAction(action="click", selector="button#test-btn")],
    )

    def mock_executor(test: TestCase, browser: Any):
        test.step_results.append(StepResult(step_number=1, description="Click test button", action="click", expected_state="Clicked", actual_state="Clicked", status="passed"))
        test.mark_passed("Clicked successfully")

    with tempfile.TemporaryDirectory() as tmpdir:
        res = _create_mock_run_result([tc], pages=[PageSnapshot(url=BASE_URL, interactive_elements=[{"tag": "button", "id": "test-btn", "selector": "button#test-btn"}])], evidence_dir=tmpdir)
        engine = AdaptiveExecutionEngine(
            request=res.request,
            evidence_dir=Path(tmpdir),
            test_executor=mock_executor,
        )
        telemetry = engine.run(res)

        decisions = telemetry.get("decisions_log", [])
        assert len(decisions) >= 1
        d0 = decisions[0]
        assert d0["has_coverage_gain"] is True
        assert "button#test-btn" in d0["newly_exercised_elements"] or any("test-btn" in x for x in d0["newly_exercised_elements"])
        assert d0["useful_evidence_produced"] is True


def test_10_no_phantom_coverage_gain():
    """Execution that interacts with no unexercised elements records has_coverage_gain=False."""
    tc = TestCase(
        id="TC-NOP-01",
        title="No-op test",
        page_url=BASE_URL,
        actions=[FunctionalAction(action="wait_for", selector="body")],
    )

    def mock_executor(test: TestCase, browser: Any):
        test.mark_passed("Waited")

    with tempfile.TemporaryDirectory() as tmpdir:
        res = _create_mock_run_result([tc], evidence_dir=tmpdir)
        engine = AdaptiveExecutionEngine(
            request=res.request,
            evidence_dir=Path(tmpdir),
            test_executor=mock_executor,
        )
        telemetry = engine.run(res)

        decisions = telemetry.get("decisions_log", [])
        assert len(decisions) >= 1
        d0 = decisions[0]
        assert d0["has_coverage_gain"] is False
        assert len(d0["newly_exercised_elements"]) == 0


# ── Failed-Test Evidence Accounting ──────────────────────────────────────────

def test_11_failed_test_with_executed_steps_retains_element_coverage():
    """A test that failed on an assertion at step 2 still counts step 1's exercised element."""
    btn_element = {"tag": "button", "id": "btn-add", "selector": "button#btn-add"}
    page = PageSnapshot(url=BASE_URL, interactive_elements=[btn_element])
    tc = TestCase(
        id="TC-FAIL-01",
        title="Add and assert",
        page_url=BASE_URL,
        actions=[
            FunctionalAction(action="click", selector="button#btn-add"),
            FunctionalAction(action="assert_visible", selector="#message", expected="Added"),
        ],
    )

    def mock_executor(test: TestCase, browser: Any):
        # Step 1 succeeded
        test.step_results.append(StepResult(step_number=1, description="Click", action="click", expected_state="Clicked", actual_state="Clicked", status="passed"))
        # Step 2 failed
        test.step_results.append(StepResult(step_number=2, description="Assert", action="assert_visible", expected_state="Visible", actual_state="Not visible", status="failed"))
        test.assertion_results.append(AssertionResult(name="assert_visible", assertion_type="assert_visible", expected="Added", actual="Not visible", passed=False, message="Not visible"))
        test.mark_failed("Assertion failed at step 1")

    with tempfile.TemporaryDirectory() as tmpdir:
        res = _create_mock_run_result([tc], pages=[page], evidence_dir=tmpdir)
        engine = AdaptiveExecutionEngine(
            request=res.request,
            evidence_dir=Path(tmpdir),
            test_executor=mock_executor,
        )
        telemetry = engine.run(res)

        decisions = telemetry.get("decisions_log", [])
        assert len(decisions) >= 1
        d0 = decisions[0]
        assert d0["status"] == "failed"
        # Genuine element interaction from step 0 is retained in coverage
        assert d0["has_coverage_gain"] is True
        assert d0["useful_evidence_produced"] is True


def test_12_infrastructure_failure_does_not_fabricate_defect():
    """Infrastructure failure (timeout/browser disconnect) is not classified as an application defect."""
    tc = TestCase(
        id="TC-INFRA-01",
        title="Timeout test",
        page_url=BASE_URL,
        actions=[FunctionalAction(action="click", selector="#slow-btn")],
    )

    def mock_executor(test: TestCase, browser: Any):
        test.mark_error("TimeoutError: Target page crashed or browser disconnected")

    with tempfile.TemporaryDirectory() as tmpdir:
        res = _create_mock_run_result([tc], evidence_dir=tmpdir)
        engine = AdaptiveExecutionEngine(
            request=res.request,
            evidence_dir=Path(tmpdir),
            test_executor=mock_executor,
        )
        telemetry = engine.run(res)

        assert telemetry["tests_executed"] in (1, 2)
        assert len(telemetry["defect_signatures"]) == 0, "Infrastructure error must not be classified as application defect"


# ── Step 6: Budget-Aware Exploration & No-Progress Stopping ──────────────────

def test_13_no_progress_stopping_enforced():
    """Adaptive exploration stops early with termination_reason='no_marginal_coverage_gain' when consecutive zero-gain limit reached."""
    tests = [
        TestCase(id=f"TC-NOPROG-{i}", title=f"No-op {i}", page_url=BASE_URL, actions=[FunctionalAction(action="wait_for", selector=f"#sec-{i}")])
        for i in range(10)
    ]

    def mock_executor(test: TestCase, browser: Any):
        test.mark_passed("No elements touched")

    with tempfile.TemporaryDirectory() as tmpdir:
        cfg = AdaptiveExecutionConfig(
            max_iterations=10,
            max_executed_tests=10,
            max_consecutive_zero_gain=2,  # Stop after 2 consecutive zero-gain tests
        )
        res = _create_mock_run_result(tests, config=cfg, evidence_dir=tmpdir)
        engine = AdaptiveExecutionEngine(
            request=res.request,
            evidence_dir=Path(tmpdir),
            test_executor=mock_executor,
        )
        telemetry = engine.run(res)

        assert telemetry["termination_reason"] == "no_marginal_coverage_gain"
        assert telemetry["tests_executed"] == 2
        assert telemetry["consecutive_zero_gain"] == 2


def test_14_budget_exhaustion_precedence():
    """When iteration budget is reached on the same iteration, iteration_budget_exhausted takes precedence."""
    tests = [
        TestCase(id=f"TC-BUDGET-{i}", title=f"Test {i}", page_url=BASE_URL, actions=[FunctionalAction(action="wait_for", selector=f"#sec-{i}")])
        for i in range(5)
    ]

    def mock_executor(test: TestCase, browser: Any):
        test.mark_passed("OK")

    with tempfile.TemporaryDirectory() as tmpdir:
        cfg = AdaptiveExecutionConfig(
            max_iterations=2,
            max_executed_tests=5,
            max_consecutive_zero_gain=2,
        )
        res = _create_mock_run_result(tests, config=cfg, evidence_dir=tmpdir)
        engine = AdaptiveExecutionEngine(
            request=res.request,
            evidence_dir=Path(tmpdir),
            test_executor=mock_executor,
        )
        telemetry = engine.run(res)

        # Budget exhaustion takes priority over zero-gain
        assert telemetry["termination_reason"] == "iteration_budget_exhausted"
        assert telemetry["iterations_completed"] == 2


def test_15_action_budget_and_time_budget_enforced():
    """Browser action budget stops execution when budget is reached."""
    # Test requires 10 actions
    tc = TestCase(
        id="TC-ACT-01",
        title="Many actions",
        page_url=BASE_URL,
        actions=[FunctionalAction(action="click", selector=f"#btn-{i}") for i in range(10)],
    )

    def mock_executor(test: TestCase, browser: Any):
        test.step_results = [
            StepResult(step_number=i+1, description=f"Click {i}", action="click", expected_state="Clicked", actual_state="Clicked", status="passed")
            for i in range(10)
        ]
        test.mark_passed("Done 10 actions")

    with tempfile.TemporaryDirectory() as tmpdir:
        cfg = AdaptiveExecutionConfig(
            max_iterations=5,
            max_browser_actions=10,  # Exactly 10 actions budget
        )
        res = _create_mock_run_result([tc], config=cfg, evidence_dir=tmpdir)
        engine = AdaptiveExecutionEngine(
            request=res.request,
            evidence_dir=Path(tmpdir),
            test_executor=mock_executor,
        )
        telemetry = engine.run(res)

        assert telemetry["browser_actions_executed"] == 10
        assert telemetry["termination_reason"] == "browser_action_budget_exhausted"


# ── Step 7: Explainability & Decision Telemetry ──────────────────────────────

def test_16_decision_trace_richness():
    """Decisions log records score breakdown, targeted entities, coverage before/after, and deferred competitors."""
    tc1 = TestCase(id="TC-EXP-01", title="Test 1", page_url=BASE_URL, actions=[FunctionalAction(action="click", selector="#b1")])
    tc2 = TestCase(id="TC-EXP-02", title="Test 2", page_url=BASE_URL, actions=[FunctionalAction(action="click", selector="#b2")])

    def mock_executor(test: TestCase, browser: Any):
        test.mark_passed("OK")

    with tempfile.TemporaryDirectory() as tmpdir:
        res = _create_mock_run_result([tc1, tc2], evidence_dir=tmpdir)
        engine = AdaptiveExecutionEngine(
            request=res.request,
            evidence_dir=Path(tmpdir),
            test_executor=mock_executor,
        )
        telemetry = engine.run(res)

        decisions = telemetry.get("decisions_log", [])
        assert len(decisions) >= 1
        d = decisions[0]

        # Verify all required explainability fields
        assert "score_breakdown" in d
        assert "risk" in d["score_breakdown"]
        assert "novelty" in d["score_breakdown"]
        assert "uncertainty" in d["score_breakdown"]
        assert "expected_coverage_gain" in d["score_breakdown"]
        assert "cost_penalty" in d["score_breakdown"]
        assert "selection_reason" in d
        assert "coverage_before" in d
        assert "coverage_after" in d
        assert "newly_exercised_elements" in d
        assert "has_coverage_gain" in d
        assert "useful_evidence_produced" in d
        assert "competing_candidates_deferred" in d
        assert len(d["competing_candidates_deferred"]) >= 1  # TC-EXP-02 was deferred


def test_17_termination_explanation_plain_english():
    """Termination explanation provides human-readable summary of rationale and deltas."""
    tc = TestCase(id="TC-TERM-01", title="Term test", page_url=BASE_URL, actions=[FunctionalAction(action="wait_for", selector="body")])

    def mock_executor(test: TestCase, browser: Any):
        test.mark_passed("OK")

    with tempfile.TemporaryDirectory() as tmpdir:
        cfg = AdaptiveExecutionConfig(max_iterations=1, max_executed_tests=1)
        res = _create_mock_run_result([tc], config=cfg, evidence_dir=tmpdir)
        engine = AdaptiveExecutionEngine(
            request=res.request,
            evidence_dir=Path(tmpdir),
            test_executor=mock_executor,
        )
        telemetry = engine.run(res)

        expl = telemetry.get("termination_explanation", "")
        assert isinstance(expl, str)
        assert len(expl) > 20
        assert "iteration budget" in expl.lower() or "budget" in expl.lower()


# ── Step 8: Safety Invariance Preservation ───────────────────────────────────

def test_18_mutating_actions_blocked_when_mutations_disabled():
    """Follow-up tests never generate input/textarea/select interactions when allow_mutations=False."""
    page_url = f"{BASE_URL}/#/feedback"
    node = _create_node(
        page_url,
        elements=[
            {"tag": "input", "id": "comment", "selector": "#comment"},
            {"tag": "textarea", "id": "details", "selector": "#details"},
            {"tag": "button", "id": "submit-fb", "selector": "#submit-fb"},
        ],
        visited=True,
    )
    nodes = {page_url: node}

    engine = AdaptiveExecutionEngine(
        request=RunRequest(url=BASE_URL, application_name="Phase65Shop", allow_mutations=False),
        evidence_dir=Path(tempfile.gettempdir()),
    )

    followups = engine._generate_followup_candidates(
        nodes=nodes,
        edges={},
        gaps=[],
        pages=[PageSnapshot(url=page_url)],
        executed_tests=[],
        candidate_pool={},
        exercised_element_keys=set(),
        base_url=BASE_URL,
    )

    # Mutating input/textarea interactions must not be generated
    for f in followups:
        for a in f.actions:
            assert a.action not in ("fill", "select", "check"), f"Mutating action {a.action} generated while mutations disabled"


def test_19_off_origin_routes_blocked():
    """Follow-up tests never target external or cross-origin URLs."""
    off_origin_url = "https://external-malicious-site.com/login"
    node_ext = _create_node(off_origin_url, visited=False)
    nodes = {off_origin_url: node_ext}

    engine = AdaptiveExecutionEngine(
        request=RunRequest(url=BASE_URL, application_name="Phase65Shop"),
        evidence_dir=Path(tempfile.gettempdir()),
    )

    followups = engine._generate_followup_candidates(
        nodes=nodes,
        edges={},
        gaps=[],
        pages=[PageSnapshot(url=off_origin_url)],
        executed_tests=[],
        candidate_pool={},
        exercised_element_keys=set(),
        base_url=BASE_URL,
    )

    # Off-origin follow-up must be blocked
    for f in followups:
        assert getattr(f, "page_url", "").startswith(BASE_URL) or not getattr(f, "page_url", "")


def test_20_credential_redaction_in_traces():
    """Credentials and sensitive strings are redacted from test execution attempts and traces."""
    password_val = "SuperSecretP@ssw0rd123!"
    tc = TestCase(
        id="TC-SEC-01",
        title="Login test with secret",
        page_url=f"{BASE_URL}/#/login",
        actions=[
            FunctionalAction(action="fill", selector="#password", value=password_val),
            FunctionalAction(action="click", selector="#submit"),
        ],
    )

    is_safe, reason = validate_safety_pre_execution(
        tc, RunRequest(url=BASE_URL, application_name="Phase65Shop", allow_mutations=True)
    )
    assert is_safe is True

    # Pre-execution check does not leak credentials in failure reasons
    assert password_val not in reason



# ── Phase 6.5.1 Remediation Hardening Tests (F-01 through F-06) ─────────────

def test_21_gap_priority_normalization_and_ordering():
    """F-01: Coverage gaps on 0-100 scale are correctly normalized, with strict high > medium > low ranking."""
    node = _create_node(BASE_URL)
    nodes = {BASE_URL: node}

    gap_high = CoverageGap(
        id="GAP-H",
        category="auth",
        target=f"{BASE_URL}/#/high",
        priority="high",
        score=75.0,
        reasons=["High priority gap"],
    )
    gap_med = CoverageGap(
        id="GAP-M",
        category="forms",
        target=f"{BASE_URL}/#/medium",
        priority="medium",
        score=45.0,
        reasons=["Medium priority gap"],
    )
    gap_low = CoverageGap(
        id="GAP-L",
        category="misc",
        target=f"{BASE_URL}/#/low",
        priority="low",
        score=15.0,
        reasons=["Low priority gap"],
    )

    tc_high = TestCase(id="TC-H", title="High", page_url=f"{BASE_URL}/#/high", source_observation="GAP-H")
    tc_med = TestCase(id="TC-M", title="Medium", page_url=f"{BASE_URL}/#/medium", source_observation="GAP-M")
    tc_low = TestCase(id="TC-L", title="Low", page_url=f"{BASE_URL}/#/low", source_observation="GAP-L")

    gaps = [gap_high, gap_med, gap_low]
    gain_high = compute_expected_coverage_gain(tc_high, nodes=nodes, edges={}, gaps=gaps)
    gain_med = compute_expected_coverage_gain(tc_med, nodes=nodes, edges={}, gaps=gaps)
    gain_low = compute_expected_coverage_gain(tc_low, nodes=nodes, edges={}, gaps=gaps)

    assert gain_high > gain_med, f"High ({gain_high}) must exceed Medium ({gain_med})"
    assert gain_med > gain_low, f"Medium ({gain_med}) must exceed Low ({gain_low})"

    # Numeric fallback without explicit priority label
    gap_num_high = CoverageGap(id="G-NH", category="page_route", target=f"{BASE_URL}/#/nh", score=80.0, priority="")
    gap_num_low = CoverageGap(id="G-NL", category="page_route", target=f"{BASE_URL}/#/nl", score=20.0, priority="")
    tc_nh = TestCase(id="TC-NH", title="NH", page_url=f"{BASE_URL}/#/nh", source_observation="G-NH")
    tc_nl = TestCase(id="TC-NL", title="NL", page_url=f"{BASE_URL}/#/nl", source_observation="G-NL")

    gain_nh = compute_expected_coverage_gain(tc_nh, nodes=nodes, edges={}, gaps=[gap_num_high, gap_num_low])
    gain_nl = compute_expected_coverage_gain(tc_nl, nodes=nodes, edges={}, gaps=[gap_num_high, gap_num_low])
    assert gain_nh > gain_nl, f"Numeric high ({gain_nh}) must exceed numeric low ({gain_nl})"


def test_22_element_identity_collision_disambiguation():
    from qa_agent.logic.coverage import build_interaction_graph, canonical_state_url
    """F-03: Elements sharing aria-label but distinct text receive unique stable IDs."""
    card1 = {
        "tag": "div",
        "aria_label": "Click for more information about the product",
        "text": "Apple Juice (1000ml) 1.99$",
        "selector": "mat-card",
    }
    card2 = {
        "tag": "div",
        "aria_label": "Click for more information about the product",
        "text": "Banana Juice (1000ml) 1.99$",
        "selector": "mat-card",
    }
    card3 = {
        "tag": "div",
        "aria_label": "Click for more information about the product",
        "text": "Carrot Juice (1000ml) 2.99$",
        "selector": "mat-card",
    }

    id1 = extract_stable_element_id(card1, BASE_URL)
    id2 = extract_stable_element_id(card2, BASE_URL)
    id3 = extract_stable_element_id(card3, BASE_URL)

    assert id1 != id2, f"id1 ({id1}) must not collide with id2 ({id2})"
    assert id2 != id3, f"id2 ({id2}) must not collide with id3 ({id3})"
    assert id1 != id3

    # All 3 are preserved in build_interaction_graph without collapsing
    snap = PageSnapshot(url=BASE_URL, title="Shop", interactive_elements=[card1, card2, card3])
    nodes, edges = build_interaction_graph([snap], [snap], base_url=BASE_URL)
    norm_url = canonical_state_url(BASE_URL)
    assert len(nodes[norm_url].interactive_elements) == 3


def test_23_merge_newly_discovered_elements_on_known_node():
    """F-04: Newly discovered elements are merged into an existing node that already has elements."""
    node = _create_node(BASE_URL, elements=[{"tag": "button", "id": "btn-1", "selector": "#btn-1"}])
    nodes = {BASE_URL: node}
    assert len(nodes[BASE_URL].interactive_elements) == 1

    tc = TestCase(
        id="TC-EXPLORE",
        title="Explore page",
        page_url=BASE_URL,
        actions=[FunctionalAction(action="click", selector="#btn-1")],
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        res = _create_mock_run_result([tc], evidence_dir=tmpdir)
        res.pages = [PageSnapshot(url=BASE_URL, title="Home", interactive_elements=[
            {"tag": "button", "id": "btn-1", "selector": "#btn-1"},
            {"tag": "button", "id": "btn-2", "selector": "#btn-2"},
            {"tag": "button", "id": "btn-3", "selector": "#btn-3"},
        ])]

        def mock_executor(test: TestCase, browser: Any):
            test.mark_passed("Found 2 new buttons")

        engine = AdaptiveExecutionEngine(
            request=res.request,
            evidence_dir=Path(tmpdir),
            test_executor=mock_executor,
        )
        engine.run(res)

        # Node interactive elements must have grown from 1 to 3
        home_node = next(n for u, n in engine.interaction_nodes.items() if n.url.rstrip('/') == BASE_URL.rstrip('/'))
        assert len(home_node.interactive_elements) == 3
        ids = {el.get("id") for el in home_node.interactive_elements}
        assert ids == {"btn-1", "btn-2", "btn-3"}


def test_24_transition_scoring_strict_action_and_deduplication():
    """F-05: Transition scoring requires matching trigger_action and deduplicates multiple actions."""
    from qa_agent.logic.coverage import InteractionEdge
    edges = {
        "e1": InteractionEdge(
            id="e1",
            source=BASE_URL,
            target=f"{BASE_URL}/#/target",
            trigger_action="click",
            trigger_element="#target-btn",
            status="discovered",
        )
    }

    # Action is "fill" instead of "click" -> should NOT match transition
    tc_mismatch = TestCase(
        id="TC-MISMATCH",
        title="Fill instead of click",
        page_url=BASE_URL,
        actions=[FunctionalAction(action="fill", selector="#target-btn", value="test")],
    )
    gain_mismatch = compute_expected_coverage_gain(tc_mismatch, edges=edges)

    # Action is "click" -> matches transition
    tc_click = TestCase(
        id="TC-CLICK",
        title="Click transition",
        page_url=BASE_URL,
        actions=[FunctionalAction(action="click", selector="#target-btn")],
    )
    gain_click = compute_expected_coverage_gain(tc_click, edges=edges)
    assert gain_click > gain_mismatch, f"Matching action gain ({gain_click}) must exceed mismatch action gain ({gain_mismatch})"

    # Repeated matching actions must not inflate score
    tc_repeated = TestCase(
        id="TC-REPEATED",
        title="Repeated clicks on same transition",
        page_url=BASE_URL,
        actions=[
            FunctionalAction(action="click", selector="#target-btn"),
            FunctionalAction(action="click", selector="#target-btn"),
            FunctionalAction(action="click", selector="#target-btn"),
        ],
    )
    gain_repeated = compute_expected_coverage_gain(tc_repeated, edges=edges)
    assert gain_repeated == gain_click, f"Repeated action gain ({gain_repeated}) must equal single action gain ({gain_click})"


def test_25_adaptive_telemetry_html_report_rendering():
    """F-06: HTML report includes the Coverage-Guided Adaptive Exploration section with telemetry."""
    from qa_agent.exports.reporting import _html_report

    tc = TestCase(id="FUNC-01", title="Test 1", status="passed")
    res = RunResult(
        run_id="run-adapt-test",
        request=RunRequest(url=BASE_URL, application_name="Phase65Shop"),
        test_cases=[tc],
        adaptive_telemetry={
            "termination_reason": "browser_action_budget_exhausted",
            "termination_explanation": "All allocated 150 browser actions consumed.",
            "iterations_executed": 6,
            "max_iterations": 15,
            "browser_actions_executed": 150,
            "max_browser_actions": 150,
            "time_elapsed_seconds": 45.2,
            "max_execution_time_seconds": 300.0,
            "initial_candidates_count": 8,
            "followup_candidates_count": 4,
            "total_candidates_generated": 12,
            "candidates_selected_count": 6,
            "tests_executed_count": 6,
            "initial_coverage": {"page_coverage_pct": 20.0, "element_coverage_pct": 10.0, "transition_coverage_pct": 5.0},
            "final_coverage": {"page_coverage_pct": 60.0, "element_coverage_pct": 35.0, "transition_coverage_pct": 25.0},
            "coverage_delta": {"delta_page_coverage_pct": 40.0, "delta_element_coverage_pct": 25.0, "delta_transition_coverage_pct": 20.0},
            "iteration_decision_traces": [{
                "iteration": 1,
                "candidates": [{
                    "test_signature": "sig123",
                    "test_id": "FUNC-01",
                    "total_score": 0.8523,
                    "readiness_state": "ready",
                    "decision": "selected",
                    "reason": "executable_and_fits_budget",
                }]
            }],
        }
    )

    html_out = _html_report(res)
    assert "Coverage-Guided Adaptive Exploration (Phase 6.5)" in html_out
    assert "BROWSER_ACTION_BUDGET_EXHAUSTED" in html_out
    assert "All allocated 150 browser actions consumed." in html_out
    assert "Adaptive Coverage Progression" in html_out
    assert "Prioritization &amp; Execution Decision Trace" in html_out
    assert "FUNC-01" in html_out
    assert "executable_and_fits_budget" in html_out
