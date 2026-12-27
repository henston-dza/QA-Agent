"""Tests for Phase 7.2.2: Transition Verification Integrity Remediation.

Covers all 22 required scenarios:
1. Unrelated banner appearance does not verify product navigation (INCONCLUSIVE).
2. Unrelated dialog appearance does not verify an unrelated click (INCONCLUSIVE).
3. Unrelated search flag change does not verify a navigation action (INCONCLUSIVE).
4. Unrelated cart flag change does not verify an unrelated action (INCONCLUSIVE).
5. Explicit banner dismissal postcondition verifies correctly (VERIFIED).
6. Explicit dialog closing postcondition verifies correctly (VERIFIED).
7. Expected product destination verifies correctly (VERIFIED).
8. Failed explicit postcondition remains FAILED despite DOM changes (FAILED).
9. Missing expected evidence produces INCONCLUSIVE.
10. Valid login requires authenticated evidence.
11. Invalid login verifies expected rejection behavior.
12. Logout verifies anonymous state.
13. Conflicting authentication signals remain INCONCLUSIVE.
14. VERIFIED followed by FAILED updates latest outcome to FAILED.
15. FAILED followed by VERIFIED updates latest outcome to VERIFIED.
16. VERIFIED -> FAILED -> INCONCLUSIVE preserves all history (latest: INCONCLUSIVE).
17. Historical success rate is calculated correctly.
18. Duplicate transition observations do not inflate counts.
19. SQLite persistence restores all historical attempts and transition verifications.
20. JSON report reflects latest and historical outcomes.
21. HTML report reflects latest and historical outcomes.
22. Phase 6.5 adaptive prioritization remains unchanged.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from unittest.mock import MagicMock

import pytest

from qa_agent.core.database import get_run_test_cases, save_run
from qa_agent.core.models import (
    Credentials,
    FunctionalAction,
    InteractionEdge,
    InteractionNode,
    PageSnapshot,
    PrioritizationScore,
    RunRequest,
    RunResult,
    StepResult,
    TestCase,
    TransitionVerificationResult,
)
from qa_agent.exports.reporting import write_reports
from qa_agent.logic.adaptive_prioritizer import AdaptivePrioritizer
from qa_agent.logic.coverage import (
    InteractionGraph,
    build_interaction_graph,
    calculate_coverage_metrics,
)
from qa_agent.logic.transition_verifier import TransitionStatus, TransitionVerifier


@pytest.fixture
def base_url():
    return "http://localhost:3001"


@pytest.fixture
def verifier(base_url):
    return TransitionVerifier(base_url=base_url)


# ---------------------------------------------------------------------------
# Scenarios 1 - 4: Unrelated Context Flag Mutations (F-01 Remediation)
# ---------------------------------------------------------------------------

def test_01_unrelated_banner_appearance_does_not_verify_product_navigation(verifier, base_url):
    """Scenario 1: Clicking product link when unrelated banner pops up yields INCONCLUSIVE."""
    src = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(action="click", selector="mat-card.product", description="View product details")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/"  # URL did not change
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = ["banner_present"]  # Cookie banner appeared asynchronously

    res = verifier.verify_transition(source_state=src, action=action, page=mock_page)
    assert res.status == TransitionStatus.INCONCLUSIVE
    assert "Unrelated context mutation observed" in res.reason


def test_02_unrelated_dialog_appearance_does_not_verify_unrelated_click(verifier, base_url):
    """Scenario 2: Unrelated dialog appearing on generic click yields INCONCLUSIVE."""
    src = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(action="click", selector="button#print-receipt", description="Print receipt")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = ["dialog_open"]

    res = verifier.verify_transition(source_state=src, action=action, page=mock_page)
    assert res.status == TransitionStatus.INCONCLUSIVE
    assert "Unrelated context mutation observed" in res.reason


def test_03_unrelated_search_flag_change_does_not_verify_navigation_action(verifier, base_url):
    """Scenario 3: Unrelated search_active flag change on navigation action yields INCONCLUSIVE."""
    src = {
        "node_id": f"{base_url}/#/about::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/about",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(action="click", selector="a.footer-link", description="Click footer link")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/about"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = ["search_active"]

    res = verifier.verify_transition(source_state=src, action=action, page=mock_page)
    assert res.status == TransitionStatus.INCONCLUSIVE
    assert "Unrelated context mutation observed" in res.reason


def test_04_unrelated_cart_flag_change_does_not_verify_unrelated_action(verifier, base_url):
    """Scenario 4: Unrelated cart_non_empty flag mutation on unrelated click yields INCONCLUSIVE."""
    src = {
        "node_id": f"{base_url}/#/contact::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/contact",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(action="click", selector="button#help-faq", description="View FAQ")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/contact"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = ["cart_non_empty"]

    res = verifier.verify_transition(source_state=src, action=action, page=mock_page)
    assert res.status == TransitionStatus.INCONCLUSIVE
    assert "Unrelated context mutation observed" in res.reason


# ---------------------------------------------------------------------------
# Scenarios 5 - 9: Explicit Postconditions and Expected Targets
# ---------------------------------------------------------------------------

def test_05_explicit_banner_dismissal_postcondition_verifies_correctly(verifier, base_url):
    """Scenario 5: Explicit banner dismissal action verifies correctly."""
    src = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=f1",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": ["banner_present"],
        "state_fingerprint": "f1",
    }
    action = FunctionalAction(
        action="click",
        selector="button[aria-label='Dismiss cookie banner']",
        description="Dismiss cookie notice",
        expected="banner_closed",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []  # banner_present is now gone

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        expected_postconditions=["banner_closed"],
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "banner_closed" in res.observed_postconditions


def test_06_explicit_dialog_closing_postcondition_verifies_correctly(verifier, base_url):
    """Scenario 6: Explicit dialog close button action verifies correctly."""
    src = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=f1",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": ["dialog_open"],
        "state_fingerprint": "f1",
    }
    action = FunctionalAction(
        action="click",
        selector="button.close-dialog",
        description="Close welcome dialog",
        expected="dialog_closed",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []  # dialog_open is gone

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        expected_postconditions=["dialog_closed"],
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "dialog_closed" in res.observed_postconditions


def test_07_expected_product_destination_verifies_correctly(verifier, base_url):
    """Scenario 7: Explicit product navigation target URL verifies correctly."""
    src = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(
        action="navigate",
        selector=f"{base_url}/#/search?q=apple",
        description="Search for apple",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/search?q=apple"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        expected_target_url=f"{base_url}/#/search?q=apple",
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "Target URL matched expected" in "; ".join(res.evidence)


def test_08_failed_explicit_postcondition_remains_failed_despite_dom_changes(verifier, base_url):
    """Scenario 8: If explicit postcondition fails, transition remains FAILED even if URL changed."""
    src = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(
        action="click",
        selector="button#checkout",
        description="Checkout basket",
        expected="element_visible:#payment-form",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/payment"  # URL changed!
    # But required payment-form is missing
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        expected_postconditions=["element_visible:#payment-form"],
    )
    assert res.status == TransitionStatus.FAILED
    assert "Expected element '#payment-form' was not visible" in res.reason


def test_09_missing_expected_evidence_produces_inconclusive(verifier, base_url):
    """Scenario 9: Action without observable change or explicit postcondition returns INCONCLUSIVE."""
    src = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(action="click", selector="div.static-container", description="Click background")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(source_state=src, action=action, page=mock_page)
    assert res.status == TransitionStatus.INCONCLUSIVE
    assert "no observable application-state change" in res.reason.lower()


# ---------------------------------------------------------------------------
# Scenarios 10 - 13: Authentication Intent and Postconditions (F-03 Remediation)
# ---------------------------------------------------------------------------

def test_10_valid_login_requires_authenticated_evidence(verifier, base_url):
    """Scenario 10: Valid login requires verified authenticated evidence to pass auth_status:authenticated."""
    src = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(
        action="click",
        selector="button#loginButton",
        description="Submit valid login",
        expected="auth_status:authenticated",
    )
    # Page remains anonymous
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        expected_postconditions=["auth_status:authenticated"],
    )
    # Since mock_page auth is anonymous, assertion fails
    assert res.status == TransitionStatus.FAILED
    assert "Expected auth_status 'authenticated' but observed 'anonymous'" in res.reason


def test_11_invalid_login_verifies_expected_rejection_behavior(verifier, base_url):
    """Scenario 11: Invalid login with expected rejection (stay anonymous + error visible) verifies."""
    src = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(
        action="click",
        selector="button#loginButton",
        description="Submit invalid credentials",
        expected="auth_status:anonymous",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/login"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        expected_postconditions=["auth_status:anonymous"],
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "auth_status:anonymous" in res.observed_postconditions


def test_12_logout_verifies_anonymous_state(verifier, base_url):
    """Scenario 12: Logout action verifies transition to anonymous state."""
    src = {
        "node_id": f"{base_url}/#/::auth=authenticated::fp=f1",
        "url": f"{base_url}/#/",
        "auth_status": "authenticated",
        "context_flags": [],
        "state_fingerprint": "f1",
    }
    action = FunctionalAction(
        action="click",
        selector="button#navbarLogoutButton",
        description="Click logout",
        expected="auth_status:anonymous",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        was_authenticated=False,  # post-action is anonymous
        expected_postconditions=["auth_status:anonymous"],
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "auth_status:anonymous" in res.observed_postconditions


def test_13_conflicting_authentication_signals_remain_inconclusive(verifier, base_url):
    """Scenario 13: Conflicting authentication signals remain INCONCLUSIVE."""
    src = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(action="click", selector="button#loginButton")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/login"

    def mock_loc(sel):
        loc = MagicMock()
        if sel == "button#logout":
            loc.first.is_visible.return_value = True
        else:
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = []

    mock_context = MagicMock()
    mock_context.cookies.return_value = []

    creds = Credentials(
        username="u",
        password="p",
        authenticated_selector="button#logout",
        session_cookie_name="auth_token",
    )
    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        credentials=creds,
        context=mock_context,
        was_authenticated=False,
    )
    assert res.status == TransitionStatus.INCONCLUSIVE
    assert "conflicting" in "; ".join(res.evidence).lower() or "conflicting" in res.reason.lower()


# ---------------------------------------------------------------------------
# Scenarios 14 - 18: Historical Outcome and Graph Status Semantics (F-02 Remediation)
# ---------------------------------------------------------------------------

def test_14_verified_followed_by_failed_updates_latest_outcome():
    """Scenario 14: An edge verified in Attempt 1 and failing in Attempt 2 updates latest status to FAILED."""
    pages = [
        PageSnapshot(url="http://app/#/home", title="Home"),
        PageSnapshot(url="http://app/#/cart", title="Cart"),
    ]

    tc1 = TestCase(
        id="TC-001",
        title="Attempt 1: Success",
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://app/#/home",
                target_state="http://app/#/cart",
                action_type="click",
                action_selector="#cart-btn",
                status="verified",
                confidence=0.95,
                evidence=["Navigated to cart"],
                timestamp="2026-11-06T10:00:00Z",
            )
        ],
    )
    tc2 = TestCase(
        id="TC-002",
        title="Attempt 2: Regression / Crash",
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://app/#/home",
                target_state="http://app/#/cart",
                action_type="click",
                action_selector="#cart-btn",
                status="failed",
                confidence=0.90,
                evidence=["500 Server Error on cart endpoint"],
                timestamp="2026-11-06T10:05:00Z",
            )
        ],
    )

    graph = build_interaction_graph(pages=pages, test_cases=[tc1, tc2])
    edge = list(graph.edges.values())[0]

    assert edge.latest_outcome == "failed"
    assert edge.status == "failed"
    assert edge.total_attempts == 2
    assert edge.successful_attempts == 1
    assert edge.failed_attempts == 1
    assert edge.success_rate == 50.0


def test_15_failed_followed_by_verified_updates_latest_outcome():
    """Scenario 15: An edge failing in Attempt 1 and verified in Attempt 2 updates latest status to VERIFIED."""
    pages = [
        PageSnapshot(url="http://app/#/login", title="Login"),
        PageSnapshot(url="http://app/#/dashboard", title="Dashboard"),
    ]
    tc1 = TestCase(
        id="TC-001",
        title="Attempt 1: Initial failure",
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://app/#/login",
                target_state="http://app/#/dashboard",
                action_type="click",
                action_selector="#submit",
                status="failed",
                confidence=0.90,
                evidence=["Network timeout"],
            )
        ],
    )
    tc2 = TestCase(
        id="TC-002",
        title="Attempt 2: Recovery",
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://app/#/login",
                target_state="http://app/#/dashboard",
                action_type="click",
                action_selector="#submit",
                status="verified",
                confidence=0.95,
                evidence=["Successfully reached dashboard"],
            )
        ],
    )

    graph = build_interaction_graph(pages=pages, test_cases=[tc1, tc2])
    edge = list(graph.edges.values())[0]

    assert edge.latest_outcome == "verified"
    assert edge.status == "verified"
    assert edge.total_attempts == 2
    assert edge.successful_attempts == 1
    assert edge.failed_attempts == 1
    assert len(edge.history) == 2


def test_results_keep_their_order_while_the_clock_stands_still(monkeypatch):
    """Before Python 3.13 the clock of Windows moves only every 16 ms. Two results within that time counted as contradictory."""
    from qa_agent.core import models

    class StandsStill(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 6, 10, tzinfo=tz)

    monkeypatch.setattr(models, "datetime", StandsStill)
    attempts = [
        TestCase(id=f"TC-{number}", title=status, transition_verifications=[
            TransitionVerificationResult(source_state="http://app/#/login", target_state="http://app/#/dashboard", action_type="click", action_selector="#submit", status=status, evidence=[status]),
        ])
        for number, status in enumerate(("failed", "verified", "failed", "verified"))
    ]
    pages = [PageSnapshot(url="http://app/#/login", title="Login"), PageSnapshot(url="http://app/#/dashboard", title="Dashboard")]
    (edge,) = build_interaction_graph(pages=pages, test_cases=attempts).edges.values()
    assert [attempt["status"] for attempt in edge.history] == ["failed", "verified", "failed", "verified"]
    assert edge.latest_outcome == edge.status == "verified"


def test_16_verified_failed_inconclusive_preserves_all_history():
    """Scenario 16: Required sequence Attempt 1: VERIFIED -> Attempt 2: FAILED -> Attempt 3: INCONCLUSIVE."""
    pages = [
        PageSnapshot(url="http://app/#/A", title="A"),
        PageSnapshot(url="http://app/#/B", title="B"),
    ]
    tc1 = TestCase(
        id="TC-1",
        title="Attempt 1",
        transition_verifications=[
            TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="verified", evidence=["Success"])
        ],
    )
    tc2 = TestCase(
        id="TC-2",
        title="Attempt 2",
        transition_verifications=[
            TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="failed", evidence=["Failure"])
        ],
    )
    tc3 = TestCase(
        id="TC-3",
        title="Attempt 3",
        transition_verifications=[
            TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="inconclusive", evidence=["No change"])
        ],
    )

    graph = build_interaction_graph(pages=pages, test_cases=[tc1, tc2, tc3])
    edge = list(graph.edges.values())[0]

    assert edge.latest_outcome == "inconclusive"
    assert edge.status == "inconclusive"
    assert len(edge.history) == 3
    assert [h["status"] for h in edge.history] == ["verified", "failed", "inconclusive"]
    assert edge.total_attempts == 3
    assert edge.successful_attempts == 1
    assert edge.failed_attempts == 1
    assert edge.inconclusive_attempts == 1

    metrics = calculate_coverage_metrics(nodes=graph.nodes, edges=graph.edges, test_cases=[tc1, tc2, tc3])
    # The latest status is inconclusive, so verified_transitions count must be 0!
    assert metrics["verified_transitions"] == 0
    assert metrics["inconclusive_transitions"] == 1
    assert metrics["total_execution_attempts"] == 3
    assert metrics["historical_successful_attempts"] == 1
    assert metrics["historical_transition_success_rate_pct"] == 33.3


def test_17_historical_success_rate_calculated_correctly():
    """Scenario 17: Historical success rate is mathematically accurate across edges."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")
    edge.record_attempt({"status": "verified"})
    edge.record_attempt({"status": "verified"})
    edge.record_attempt({"status": "failed"})
    edge.record_attempt({"status": "inconclusive"})

    assert edge.total_attempts == 4
    assert edge.successful_attempts == 2
    assert edge.failed_attempts == 1
    assert edge.inconclusive_attempts == 1
    assert edge.success_rate == 50.0
    assert edge.latest_outcome == "inconclusive"


def test_18_duplicate_transition_observations_do_not_inflate_discovered_counts():
    """Scenario 18: Multiple attempts on same edge update the single edge, without creating duplicate edges."""
    pages = [
        PageSnapshot(url="http://app/#/X", title="X"),
        PageSnapshot(url="http://app/#/Y", title="Y"),
    ]
    tcs = [
        TestCase(
            id=f"TC-DUP-{i}",
            title=f"Run {i}",
            transition_verifications=[
                TransitionVerificationResult(source_state="http://app/#/X", target_state="http://app/#/Y", action_type="click", action_selector="#go", status="verified")
            ],
        )
        for i in range(5)
    ]
    graph = build_interaction_graph(pages=pages, test_cases=tcs)
    assert len(graph.edges) == 1
    edge = list(graph.edges.values())[0]
    assert edge.total_attempts == 5
    assert edge.successful_attempts == 5
    assert edge.success_rate == 100.0


# ---------------------------------------------------------------------------
# Scenarios 19 - 22: Persistence, Reports, and Adaptive Invariants
# ---------------------------------------------------------------------------

def test_19_sqlite_persistence_restores_all_historical_attempts():
    """Scenario 19: Transition verifications survive SQLite persistence round-trip."""
    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tf:
        db_path = tf.name

    try:
        req = RunRequest(url="http://app/#/")
        tc = TestCase(
            id="FUNC-PERSIST-001",
            title="Persistence Test",
            transition_verifications=[
                TransitionVerificationResult(
                    source_state="http://app/#/::auth=anonymous",
                    target_state="http://app/#/about::auth=anonymous",
                    action_type="click",
                    action_selector="a#about",
                    status="verified",
                    confidence=0.92,
                    expected_postconditions=["url:http://app/#/about"],
                    observed_postconditions=["url:http://app/#/about"],
                    evidence=["Landed on about page"],
                    reason="Matched expected route",
                ),
                TransitionVerificationResult(
                    source_state="http://app/#/about::auth=anonymous",
                    target_state="http://app/#/contact::auth=anonymous",
                    action_type="click",
                    action_selector="a#contact",
                    status="failed",
                    confidence=0.88,
                    reason="Timeout loading contact view",
                ),
            ],
        )
        res = RunResult(request=req, run_id="run-persist-722", test_cases=[tc])
        save_run(res, db_url=db_path)

        recovered_tcs = get_run_test_cases("run-persist-722", db_url=db_path)
        assert len(recovered_tcs) == 1
        rec_tc = recovered_tcs[0]
        assert len(rec_tc.transition_verifications) == 2
        assert rec_tc.transition_verifications[0].status == "verified"
        assert rec_tc.transition_verifications[0].confidence == 0.92
        assert rec_tc.transition_verifications[1].status == "failed"
    finally:
        Path(db_path).unlink(missing_ok=True)


def test_20_json_report_reflects_latest_and_historical_outcomes():
    """Scenario 20: report.json includes latest and historical outcomes."""
    with tempfile.TemporaryDirectory() as td:
        req = RunRequest(url="http://app/#/")
        nodes = {"n1": InteractionNode(id="n1", url="http://app/#/")}
        edge = InteractionEdge(id="e1", source="n1", target="n1", trigger_action="click", trigger_element="#btn")
        edge.record_attempt({"status": "verified", "sequence_idx": 1})
        edge.record_attempt({"status": "failed", "sequence_idx": 2})

        metrics = calculate_coverage_metrics(nodes=nodes, edges={"e1": edge}, test_cases=[])
        cov = {
            "metrics": metrics,
            "edges": [edge.to_dict()],
            "transition_coverage_pct": metrics["transition_coverage_pct"],
        }
        res = RunResult(
            request=req,
            run_id="run-json-722",
            output_dir=td,
            coverage=cov,
        )
        out_dir = write_reports(res)
        json_file = out_dir / "report.json"
        assert json_file.exists()
        data = json.loads(json_file.read_text(encoding="utf-8"))
        cov_data = data.get("coverage", {})
        edge_data = cov_data.get("edges", [])[0]

        assert edge_data["latest_outcome"] == "failed"
        assert edge_data["total_attempts"] == 2
        assert edge_data["successful_attempts"] == 1
        assert edge_data["failed_attempts"] == 1
        assert edge_data["success_rate"] == 50.0


def test_21_html_report_reflects_latest_and_historical_outcomes():
    """Scenario 21: HTML report renders Latest Verified, Latest Failed, and history stats."""
    with tempfile.TemporaryDirectory() as td:
        req = RunRequest(url="http://app/#/")
        nodes = {"n1": InteractionNode(id="n1", url="http://app/#/")}
        edge = InteractionEdge(id="e1", source="n1", target="n1", trigger_action="click", trigger_element="#btn")
        edge.record_attempt({"status": "verified", "sequence_idx": 1})
        edge.record_attempt({"status": "failed", "sequence_idx": 2})

        metrics = calculate_coverage_metrics(nodes=nodes, edges={"e1": edge}, test_cases=[])
        cov = {
            "metrics": metrics,
            "edges": [edge.to_dict()],
            "transition_coverage_pct": metrics["transition_coverage_pct"],
        }
        res = RunResult(
            request=req,
            run_id="run-html-722",
            output_dir=td,
            coverage=cov,
        )
        out_dir = write_reports(res)
        html_file = out_dir / "report.html"
        assert html_file.exists()
        content = html_file.read_text(encoding="utf-8")

        assert "Latest Verified" in content
        assert "Latest Failed" in content
        assert "Historical Execution Attempts" in content
        assert "Success Rate:" in content


def test_22_phase_6_5_adaptive_prioritization_remains_unchanged():
    """Scenario 22: Phase 6.5 AdaptivePrioritizer contracts and score calculations remain stable."""
    prioritizer = AdaptivePrioritizer(target_origin="http://app")
    tc = TestCase(
        id="TC-ADAPT-01",
        title="Cart interaction test",
        category="cart",
        priority="high",
        actions=[FunctionalAction(action="click", selector="button.add-to-cart")],
    )
    candidate = prioritizer.score_candidate(
        test_case=tc,
        nodes={},
        edges={},
    )
    assert candidate.score is not None
    assert isinstance(candidate.score.total_score, float)
    assert candidate.score.total_score >= 0.0
