"""Regression and validation tests for Phase 6.4.6 remediation.

Validates:
1. An action selector using button[routerlink='/basket'] matches a discovered button with equivalent routerlink metadata.
2. An action selector using aria-label matches the corresponding discovered element.
3. An action selector using data-testid matches the corresponding element.
4. Composite selectors are handled without falsely attributing unrelated elements.
5. Supported :has() selectors do not crash coverage analysis.
6. An element discovered through multiple selectors is counted only once.
7. A newly visited page contributes newly observed elements without duplicate records.
8. A page visit alone does not count all its elements as exercised.
9. Planned but unexecuted actions do not inflate exercised-element coverage.
10. Executed actions with sufficient evidence can contribute to exercised-element coverage.
11. Failed test execution preserves genuine interaction evidence without assuming every planned action executed.
12. An SPA that renders interactive elements after a delay can be discovered within a bounded timeout.
13. A page with no interactive elements is handled safely.
14. Coverage percentages remain bounded (between 0% and 100%).
15. Existing coverage invariants continue to hold.
"""
import pytest
from qa_agent.core.models import (
    AssertionResult,
    FunctionalAction,
    InteractionNode,
    InteractionEdge,
    PageSnapshot,
    RunRequest,
    StepResult,
    TestCase,
)
from qa_agent.browsering.browser import _wait_for_page_readiness
from qa_agent.logic.coverage import (
    build_interaction_graph,
    calculate_coverage_metrics,
    extract_selector_components,
    extract_stable_element_id,
    match_element_selector,
)


def test_1_action_matches_routerlink_metadata():
    """Verify button[routerlink='/basket'] matches discovered element with routerlink='/basket'."""
    btn = {
        "tag": "button",
        "id": "",
        "name": "",
        "aria_label": "Show the shopping cart",
        "routerlink": "/basket",
        "router_link": "/basket",
        "selector": "button[aria-label*='Show the shopping ca' i]",
    }
    sel = "button[routerlink='/basket'] span.warn-notification, .fa-layers-counter"
    comps = extract_selector_components(sel)
    matched = any(match_element_selector(c, btn)[0] for c in comps)
    assert matched is True, "Expected button[routerlink='/basket'] to match button with routerlink metadata"


def test_2_action_matches_aria_label():
    """Verify action selector using aria-label matches the corresponding element."""
    btn = {
        "tag": "button",
        "aria_label": "Add to Basket",
        "selector": "button[aria-label*='Add to Basket' i]",
    }
    sel = "button[aria-label*='Add to Basket' i]"
    comps = extract_selector_components(sel)
    matched = any(match_element_selector(c, btn)[0] for c in comps)
    assert matched is True, "Expected selector to match element by aria-label"


def test_3_action_matches_data_testid():
    """Verify action selector using data-testid matches the corresponding element."""
    btn = {
        "tag": "button",
        "data_testid": "checkout-button",
        "selector": "button[data-testid='checkout-button']",
    }
    sel = "[data-testid='checkout-button']"
    comps = extract_selector_components(sel)
    matched = any(match_element_selector(c, btn)[0] for c in comps)
    assert matched is True, "Expected [data-testid='checkout-button'] to match element with data_testid"


def test_4_composite_selectors_do_not_falsely_attribute():
    """Verify composite selector textarea, mat-card, form does not falsely attribute unrelated button."""
    btn = {
        "tag": "button",
        "id": "submit-btn",
        "aria_label": "Submit",
        "selector": "#submit-btn",
    }
    sel = "textarea, mat-card, form"
    comps = extract_selector_components(sel)
    matched = any(match_element_selector(c, btn)[0] for c in comps)
    assert matched is False, "Button must not match selector targeting textarea, mat-card, form"

    # But it must match a textarea correctly
    txt = {
        "tag": "textarea",
        "id": "comment",
        "selector": "#comment",
    }
    txt_matched = any(match_element_selector(c, txt)[0] for c in comps)
    assert txt_matched is True, "Textarea must match textarea component of list"


def test_5_supported_has_selectors_do_not_crash_and_match():
    """Verify :has() selectors parse without crash and match elements with appropriate inner structure."""
    trash_btn = {
        "tag": "button",
        "attributes": {"data-icon": "trash-alt"},
        "text": "trash",
        "selector": "button.mat-icon-button",
    }
    sel = "mat-row button:has(svg[data-icon='trash-alt'])"
    comps = extract_selector_components(sel)
    assert len(comps) >= 1
    matched, reason = match_element_selector(comps[0], trash_btn)
    assert matched is True
    assert "attributes_match" in reason or "has_" in reason


def test_6_element_discovered_through_multiple_selectors_counted_only_once():
    """Verify an element discovered or exercised multiple times is counted exactly once."""
    p = PageSnapshot(
        url="http://localhost:3001/#/",
        interactive_elements=[
            {
                "tag": "button",
                "id": "basket-btn",
                "aria_label": "Basket",
                "routerlink": "/basket",
                "selector": "#basket-btn",
            }
        ],
    )
    # Test executes 3 actions that all target this same basket button via different selectors
    tc = TestCase(
        id="TC-MULTI-SEL",
        title="Multi selector test",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[
            FunctionalAction(action="click", selector="#basket-btn"),
            FunctionalAction(action="click", selector="button[routerlink='/basket']"),
            FunctionalAction(action="assert_text", selector="button[aria-label*='Basket' i]"),
        ],
    )
    nodes, edges = build_interaction_graph([p], [tc], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [tc])

    assert metrics["observed_interactive_elements"] == 1
    assert metrics["exercised_interactive_elements"] == 1
    assert metrics["element_coverage_pct"] == 100.0


def test_7_newly_visited_page_contributes_elements_without_duplicates():
    """Verify newly visited page discovered during execution adds observed elements without duplicates."""
    p_initial = PageSnapshot(
        url="http://localhost:3001/#/",
        interactive_elements=[{"tag": "button", "id": "home-btn", "selector": "#home-btn"}],
    )
    p_basket = PageSnapshot(
        url="http://localhost:3001/#/basket",
        interactive_elements=[
            {"tag": "button", "id": "checkout-btn", "selector": "#checkout-btn"},
            {"tag": "button", "id": "checkout-btn", "selector": "#checkout-btn"},  # duplicate in snapshot
        ],
    )
    tc = TestCase(
        id="TC-NAV-BASKET",
        title="Basket Navigation",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[FunctionalAction(action="click", selector="#checkout-btn")],
        discovered_pages=[p_basket],
    )
    nodes, edges = build_interaction_graph([p_initial], [tc], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [tc])

    # 1 element from home + 1 deduped element from basket = 2 total
    assert metrics["observed_interactive_elements"] == 2
    assert metrics["exercised_interactive_elements"] == 1
    assert metrics["element_coverage_pct"] == 50.0
    assert "http://localhost:3001/#/basket" in nodes


def test_8_page_visit_alone_does_not_count_elements_as_exercised():
    """Verify visiting a page does not mark all its observed elements as exercised."""
    p = PageSnapshot(
        url="http://localhost:3001/#/products",
        interactive_elements=[
            {"tag": "button", "id": "btn-1", "selector": "#btn-1"},
            {"tag": "button", "id": "btn-2", "selector": "#btn-2"},
            {"tag": "button", "id": "btn-3", "selector": "#btn-3"},
        ],
    )
    tc = TestCase(
        id="TC-VISIT-ONLY",
        title="Visit Only",
        status="passed",
        page_url="http://localhost:3001/#/products",
        actions=[],  # Visited the page, but exercised 0 elements
    )
    nodes, edges = build_interaction_graph([p], [tc], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [tc])

    assert metrics["observed_interactive_elements"] == 3
    assert metrics["exercised_interactive_elements"] == 0
    assert metrics["element_coverage_pct"] == 0.0


def test_9_planned_unexecuted_actions_do_not_inflate_coverage():
    """Verify planned actions beyond execution failure depth do NOT count toward element coverage."""
    p = PageSnapshot(
        url="http://localhost:3001/#/",
        interactive_elements=[
            {"tag": "button", "id": "step1-btn", "selector": "#step1-btn"},
            {"tag": "button", "id": "step2-btn", "selector": "#step2-btn"},
            {"tag": "button", "id": "unreached-btn", "selector": "#unreached-btn"},
        ],
    )
    # Test has 3 planned actions, but step 2 failed, so step 3 was NEVER executed
    tc = TestCase(
        id="TC-FAIL-STEP2",
        title="Failed step 2",
        status="failed",
        page_url="http://localhost:3001/#/",
        actions=[
            FunctionalAction(action="click", selector="#step1-btn"),
            FunctionalAction(action="click", selector="#step2-btn"),
            FunctionalAction(action="click", selector="#unreached-btn"),  # planned but unexecuted!
        ],
        step_results=[
            StepResult(step_number=1, description="Step 1", action="click", expected_state="ok", actual_state="ok", status="passed"),
            StepResult(step_number=2, description="Step 2", action="click", expected_state="ok", actual_state="timeout", status="failed"),
        ],
    )
    nodes, edges = build_interaction_graph([p], [tc], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [tc])

    assert metrics["observed_interactive_elements"] == 3
    # Step 1 passed (exercised), step 2 failed (exercised/attempted), step 3 was NOT executed
    assert metrics["exercised_interactive_elements"] == 2
    exercised_ids = [d["element_id"] for d in metrics["exercised_element_details"]]
    assert any("unreached-btn" in el_id for el_id in exercised_ids) is False


def test_10_executed_actions_with_evidence_contribute_to_coverage():
    """Verify executed actions with passing step evidence contribute to coverage."""
    p = PageSnapshot(
        url="http://localhost:3001/#/",
        interactive_elements=[
            {"tag": "button", "id": "action-btn", "selector": "#action-btn"},
        ],
    )
    tc = TestCase(
        id="TC-PASS-STEP",
        title="Pass Step",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[FunctionalAction(action="click", selector="#action-btn")],
        step_results=[
            StepResult(step_number=1, description="Click action", action="click", expected_state="ok", actual_state="ok", status="passed"),
        ],
    )
    nodes, edges = build_interaction_graph([p], [tc], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [tc])

    assert metrics["observed_interactive_elements"] == 1
    assert metrics["exercised_interactive_elements"] == 1
    assert metrics["element_coverage_pct"] == 100.0


def test_11_failed_test_preserves_genuine_interaction_evidence():
    """Verify a failed test still registers the interaction that passed before the failure occurred."""
    p = PageSnapshot(
        url="http://localhost:3001/#/",
        interactive_elements=[
            {"tag": "button", "id": "setup-step-btn", "selector": "#setup-step-btn"},
            {"tag": "button", "id": "broken-step-btn", "selector": "#broken-step-btn"},
        ],
    )
    tc = TestCase(
        id="TC-PARTIAL-FAIL",
        title="Partial Fail",
        status="failed",
        failure_reason="Assertion error on step 2",
        page_url="http://localhost:3001/#/",
        actions=[
            FunctionalAction(action="click", selector="#setup-step-btn"),
            FunctionalAction(action="click", selector="#broken-step-btn"),
        ],
        step_results=[
            StepResult(step_number=1, description="Step 1", action="click", expected_state="ok", actual_state="ok", status="passed"),
            StepResult(step_number=2, description="Step 2", action="click", expected_state="ok", actual_state="error", status="failed"),
        ],
    )
    nodes, edges = build_interaction_graph([p], [tc], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [tc])

    # Both step 1 and step 2 were attempted/executed
    assert metrics["observed_interactive_elements"] == 2
    assert metrics["exercised_interactive_elements"] == 2


def test_12_spa_delayed_dom_discovery_within_bounded_timeout():
    """Verify DOM readiness polling terminates within a bounded interval on delayed elements."""
    import time

    class MockLocator:
        def __init__(self, count_val=0):
            self._count = count_val
        def count(self):
            return self._count
        def locator(self, *args, **kwargs):
            return self
        @property
        def first(self):
            return self
        def is_visible(self, timeout=100):
            return False

    class MockPage:
        def __init__(self):
            self.eval_count = 0
        def wait_for_load_state(self, *args, **kwargs):
            pass
        def locator(self, sel):
            return MockLocator(0)
        def wait_for_timeout(self, ms):
            time.sleep(min(ms / 1000.0, 0.05))
        def evaluate(self, script):
            self.eval_count += 1
            # Simulate elements becoming available on 3rd poll
            return 15 if self.eval_count >= 3 else 5

    mock_page = MockPage()
    t0 = time.perf_counter()
    _wait_for_page_readiness(mock_page, max_wait_ms=1000)
    elapsed = time.perf_counter() - t0
    # Must finish quickly (< 1.5s) without unbounded loop
    assert elapsed < 1.5, f"DOM readiness took too long: {elapsed}s"
    assert mock_page.eval_count >= 2


def test_13_page_with_no_interactive_elements_handled_safely():
    """Verify a page with 0 interactive elements does not divide by zero or crash."""
    p_empty = PageSnapshot(
        url="http://localhost:3001/#/terms",
        title="Terms of Service",
        interactive_elements=[],
    )
    nodes, edges = build_interaction_graph([p_empty], [], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [])

    assert metrics["observed_interactive_elements"] == 0
    assert metrics["exercised_interactive_elements"] == 0
    assert metrics["element_coverage_pct"] == 0.0
    assert "0.0% (0 of 0 observed interactive elements exercised)" in metrics["element_coverage_explanation"]


def test_14_coverage_percentages_remain_strictly_bounded():
    """Verify that coverage percentages are always clamped between 0.0% and 100.0%."""
    p = PageSnapshot(
        url="http://localhost:3001/#/",
        interactive_elements=[{"tag": "button", "id": "btn", "selector": "#btn"}],
    )
    tc = TestCase(
        id="TC-BOUNDS",
        title="Bounds test",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[FunctionalAction(action="click", selector="#btn")],
    )
    nodes, edges = build_interaction_graph([p], [tc], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [tc])

    assert 0.0 <= metrics["page_coverage_pct"] <= 100.0
    assert 0.0 <= metrics["element_coverage_pct"] <= 100.0
    assert 0.0 <= metrics["transition_coverage_pct"] <= 100.0


def test_15_existing_coverage_tests_continue_to_pass():
    """Verify that existing synthetic unit tests continue to match exact IDs and selectors."""
    p = PageSnapshot(
        url="http://localhost:3001/#/",
        interactive_elements=[
            {"tag": "button", "id": "search-btn", "name": "search", "selector": "button#search-btn"},
            {"tag": "input", "id": "email-input", "name": "email", "selector": "input#email-input"},
        ],
    )
    tc = TestCase(
        id="TC-LEGACY",
        title="Legacy matching",
        status="passed",
        page_url="http://localhost:3001/#/",
        actions=[
            FunctionalAction(action="click", selector="#search-btn"),
            FunctionalAction(action="fill", selector="input[name='email']", value="test@example.com"),
        ],
    )
    nodes, edges = build_interaction_graph([p], [tc], base_url="http://localhost:3001")
    metrics = calculate_coverage_metrics(nodes, edges, [tc])

    assert metrics["observed_interactive_elements"] == 2
    assert metrics["exercised_interactive_elements"] == 2
    assert metrics["element_coverage_pct"] == 100.0
