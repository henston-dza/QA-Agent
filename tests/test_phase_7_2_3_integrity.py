"""Tests for Phase 7.2.3: Transition Verification Integrity Corrections.

Covers all 18 required scenarios across three main findings:

Navigation:
1. Expected URL matches: VERIFIED.
2. Expected URL does not match: FAILED.
3. Unexplained URL change: INCONCLUSIVE.
4. Unexpected error redirect: UNEXPECTED_TRANSITION.
5. Valid SPA hash navigation to the intended target: VERIFIED.
6. Navigation remains within existing same-origin safety rules.

Invalid Login:
7. Anonymous state plus explicit rejection evidence: VERIFIED.
8. Anonymous state without rejection evidence: FAILED when rejection is explicitly expected.
9. Anonymous state plus unrelated banner: not VERIFIED.
10. Conflicting authentication signals: INCONCLUSIVE.
11. Successful login remains VERIFIED.
12. Logout remains VERIFIED.

Historical Attempt Ordering:
13. Four attempts supplied in shuffled order.
14. Correct chronological reconstruction.
15. Correct latest outcome.
16. Correct historical success rate.
17. Duplicate attempt prevention.
18. Persistence and recovery preserve ordering.
"""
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
    RunRequest,
    RunResult,
    TestCase,
    TransitionVerificationResult,
)
from qa_agent.logic.coverage import (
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
# Finding 1: Navigation Scenarios (1 - 6)
# ---------------------------------------------------------------------------

def test_01_expected_url_matches(verifier, base_url):
    """Scenario 1: Expected URL matches produces VERIFIED."""
    src = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(action="navigate", value=f"{base_url}/#/about")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/about"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        expected_target_url=f"{base_url}/#/about",
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "url:http://localhost:3001/#/about" in res.observed_postconditions


def test_02_expected_url_does_not_match(verifier, base_url):
    """Scenario 2: Expected URL does not match produces FAILED."""
    src = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(action="navigate", value=f"{base_url}/#/about")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/contact"  # Landed on wrong route
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        expected_target_url=f"{base_url}/#/about",
    )
    assert res.status == TransitionStatus.FAILED
    assert "Expected URL" in res.reason


def test_03_unexplained_url_change(verifier, base_url):
    """Scenario 3: Unexplained URL change without expected destination produces INCONCLUSIVE."""
    src = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    # Generic click without expected URL, href, or routerlink
    action = FunctionalAction(action="click", selector="button#random-trigger", description="Click button")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/unexpected-subpage"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.locator.return_value.first.get_attribute.return_value = None
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(source_state=src, action=action, page=mock_page)
    assert res.status == TransitionStatus.INCONCLUSIVE
    assert "Unexplained URL transition" in res.reason


def test_04_unexpected_error_redirect(verifier, base_url):
    """Scenario 4: Unexpected redirect to error path produces UNEXPECTED_TRANSITION."""
    src = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(action="click", selector="button#corrupted-action")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/error"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(source_state=src, action=action, page=mock_page)
    assert res.status == TransitionStatus.UNEXPECTED_TRANSITION
    assert "Unexpected redirection" in res.reason


def test_05_valid_spa_hash_navigation_to_intended_target(verifier, base_url):
    """Scenario 5: Valid SPA hash navigation matching href produces VERIFIED."""
    src = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
        "interactive_elements": [
            {"selector": "a#contact-link", "href": "#/contact"}
        ],
    }
    action = FunctionalAction(action="click", selector="a#contact-link", description="Contact Us")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/contact"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.locator.return_value.first.get_attribute.return_value = "#/contact"
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(source_state=src, action=action, page=mock_page)
    assert res.status == TransitionStatus.VERIFIED
    assert "URL transition observed" in "; ".join(res.evidence)


def test_06_navigation_remains_within_same_origin(verifier, base_url):
    """Scenario 6: Out-of-origin link is not accepted as action-derived target."""
    src = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
        "interactive_elements": [
            {"selector": "a#external-link", "href": "https://malicious-external-site.com/phish"}
        ],
    }
    action = FunctionalAction(action="click", selector="a#external-link")
    mock_page = MagicMock()
    mock_page.url = "https://malicious-external-site.com/phish"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.locator.return_value.first.get_attribute.return_value = "https://malicious-external-site.com/phish"
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(source_state=src, action=action, page=mock_page)
    # Since external origin target is rejected by same_origin check, it's treated as unexplained
    assert res.status == TransitionStatus.INCONCLUSIVE
    assert "Unexplained URL transition" in res.reason


# ---------------------------------------------------------------------------
# Finding 2: Invalid Login Scenarios (7 - 12)
# ---------------------------------------------------------------------------

def test_07_anonymous_state_plus_explicit_rejection_evidence(verifier, base_url):
    """Scenario 7: Anonymous state + explicit login rejection evidence produces VERIFIED."""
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
        expected="auth_status:anonymous, login_rejected",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/login"

    def mock_loc(sel):
        loc = MagicMock()
        if sel in (".error", "[role='alert']", "mat-error", ".mat-simple-snack-bar-content"):
            loc.count.return_value = 1
            loc.first.is_visible.return_value = True
            loc.first.text_content.return_value = "Invalid email or password."
        else:
            loc.count.return_value = 0
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        expected_postconditions=["auth_status:anonymous", "login_rejected"],
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "login_rejected" in res.observed_postconditions
    assert "Login rejection verified" in "; ".join(res.evidence)


def test_08_anonymous_state_without_rejection_evidence_fails_when_expected(verifier, base_url):
    """Scenario 8: Anonymous state without rejection evidence fails when rejection is explicitly expected."""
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
        expected="auth_status:anonymous, login_rejected",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/login"
    # No error indicator is displayed
    mock_page.locator.return_value.count.return_value = 0
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        expected_postconditions=["auth_status:anonymous", "login_rejected"],
    )
    assert res.status == TransitionStatus.FAILED
    assert "Expected login rejection condition" in res.reason


def test_09_anonymous_state_plus_unrelated_banner_not_verified(verifier, base_url):
    """Scenario 9: Unrelated cookie banner does not count as login rejection."""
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
        expected="auth_status:anonymous, login_rejected",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/login"

    def mock_loc(sel):
        loc = MagicMock()
        # Cookie banner is visible, but contains no auth rejection keywords
        if "banner" in sel or "cookie" in sel or "[role='alert']" in sel:
            loc.count.return_value = 1
            loc.first.is_visible.return_value = True
            loc.first.text_content.return_value = "This website uses cookies for user analytics."
        else:
            loc.count.return_value = 0
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = ["banner_present"]

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        expected_postconditions=["auth_status:anonymous", "login_rejected"],
    )
    assert res.status == TransitionStatus.FAILED
    assert "Expected login rejection condition" in res.reason


def test_10_conflicting_authentication_signals(verifier, base_url):
    """Scenario 10: Conflicting authentication signals remain INCONCLUSIVE."""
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


def test_11_successful_login_remains_verified(verifier, base_url):
    """Scenario 11: Valid login with authenticated state remains VERIFIED."""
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
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/"

    def mock_loc(sel):
        loc = MagicMock()
        if sel == "button#navbarAccount":
            loc.first.is_visible.return_value = True
        else:
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = []

    creds = Credentials(
        username="admin",
        password="password",
        authenticated_selector="button#navbarAccount",
    )
    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        credentials=creds,
        was_authenticated=False,
        expected_postconditions=["auth_status:authenticated"],
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "auth_status:authenticated" in res.observed_postconditions


def test_12_logout_remains_verified(verifier, base_url):
    """Scenario 12: Logout transition remains VERIFIED."""
    src = {
        "node_id": f"{base_url}/#/::auth=authenticated::fp=f1",
        "url": f"{base_url}/#/",
        "auth_status": "authenticated",
        "context_flags": [],
        "state_fingerprint": "f1",
    }
    action = FunctionalAction(
        action="click",
        selector="button#navbarLogout",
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
        was_authenticated=False,
        expected_postconditions=["auth_status:anonymous"],
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "auth_status:anonymous" in res.observed_postconditions


# ---------------------------------------------------------------------------
# Finding 3: Cross-Run Attempt Ordering Scenarios (13 - 18)
# ---------------------------------------------------------------------------

def test_13_cross_run_attempt_ordering_reconstruction():
    """Scenario 13: Four attempts across runs supplied in shuffled order reconstruct chronologically."""
    pages = [
        PageSnapshot(url="http://app/#/A", title="A"),
        PageSnapshot(url="http://app/#/B", title="B"),
    ]
    tc_d = TestCase(
        id="TC-D",
        title="Run D",
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://app/#/A",
                target_state="http://app/#/B",
                action_type="click",
                action_selector="#btn",
                status="verified",
                timestamp="2026-11-06T10:15:00Z",
            )
        ],
    )
    tc_b = TestCase(
        id="TC-B",
        title="Run B",
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://app/#/A",
                target_state="http://app/#/B",
                action_type="click",
                action_selector="#btn",
                status="failed",
                timestamp="2026-11-06T10:05:00Z",
            )
        ],
    )
    tc_a = TestCase(
        id="TC-A",
        title="Run A",
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://app/#/A",
                target_state="http://app/#/B",
                action_type="click",
                action_selector="#btn",
                status="verified",
                timestamp="2026-11-06T10:00:00Z",
            )
        ],
    )
    tc_c = TestCase(
        id="TC-C",
        title="Run C",
        transition_verifications=[
            TransitionVerificationResult(
                source_state="http://app/#/A",
                target_state="http://app/#/B",
                action_type="click",
                action_selector="#btn",
                status="inconclusive",
                timestamp="2026-11-06T10:10:00Z",
            )
        ],
    )

    graph = build_interaction_graph(pages=pages, test_cases=[tc_d, tc_b, tc_a, tc_c])
    edge = list(graph.edges.values())[0]

    assert len(edge.history) == 4
    chronological_statuses = [h["status"] for h in edge.history]
    assert chronological_statuses == ["verified", "failed", "inconclusive", "verified"]


def test_14_chronological_timestamps_preserved():
    """Scenario 14: Chronological timestamps are preserved in history."""
    pages = [
        PageSnapshot(url="http://app/#/A", title="A"),
        PageSnapshot(url="http://app/#/B", title="B"),
    ]
    tc_b = TestCase(
        id="TC-B",
        title="Run B",
        transition_verifications=[
            TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="failed", timestamp="2026-11-06T10:05:00Z")
        ],
    )
    tc_a = TestCase(
        id="TC-A",
        title="Run A",
        transition_verifications=[
            TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="verified", timestamp="2026-11-06T10:00:00Z")
        ],
    )
    graph = build_interaction_graph(pages=pages, test_cases=[tc_b, tc_a])
    edge = list(graph.edges.values())[0]
    assert [h["timestamp"] for h in edge.history] == ["2026-11-06T10:00:00Z", "2026-11-06T10:05:00Z"]


def test_15_correct_latest_outcome():
    """Scenario 15: Latest outcome reflects the most recent chronological attempt."""
    pages = [
        PageSnapshot(url="http://app/#/A", title="A"),
        PageSnapshot(url="http://app/#/B", title="B"),
    ]
    tc_d = TestCase(
        id="TC-D",
        title="Run D",
        transition_verifications=[
            TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="verified", timestamp="2026-11-06T10:15:00Z")
        ],
    )
    tc_c = TestCase(
        id="TC-C",
        title="Run C",
        transition_verifications=[
            TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="inconclusive", timestamp="2026-11-06T10:10:00Z")
        ],
    )
    graph = build_interaction_graph(pages=pages, test_cases=[tc_d, tc_c])
    edge = list(graph.edges.values())[0]
    assert edge.latest_outcome == "verified"
    assert edge.status == "verified"


def test_16_correct_historical_success_rate():
    """Scenario 16: Correct historical success rate across chronological attempts."""
    pages = [
        PageSnapshot(url="http://app/#/A", title="A"),
        PageSnapshot(url="http://app/#/B", title="B"),
    ]
    tcs = [
        TestCase(id="T1", title="T1", transition_verifications=[TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="verified", timestamp="2026-11-06T10:00:00Z")]),
        TestCase(id="T2", title="T2", transition_verifications=[TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="failed", timestamp="2026-11-06T10:05:00Z")]),
        TestCase(id="T3", title="T3", transition_verifications=[TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="inconclusive", timestamp="2026-11-06T10:10:00Z")]),
        TestCase(id="T4", title="T4", transition_verifications=[TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="verified", timestamp="2026-11-06T10:15:00Z")]),
    ]
    graph = build_interaction_graph(pages=pages, test_cases=tcs)
    edge = list(graph.edges.values())[0]
    assert edge.total_attempts == 4
    assert edge.successful_attempts == 2
    assert edge.failed_attempts == 1
    assert edge.inconclusive_attempts == 1
    assert edge.success_rate == 50.0

    metrics = calculate_coverage_metrics(nodes=graph.nodes, edges=graph.edges, test_cases=tcs)
    assert metrics["historical_transition_success_rate_pct"] == 50.0


def test_17_duplicate_attempt_prevention():
    """Scenario 17: Duplicate attempts on same edge are not counted twice."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    attempt_1 = {"run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"}
    attempt_duplicate = {"run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"}
    attempt_2 = {"run_id": "r2", "test_id": "t1", "status": "failed", "timestamp": "2026-11-06T10:05:00Z"}

    edge.record_attempt(attempt_1)
    edge.record_attempt(attempt_duplicate)
    edge.record_attempt(attempt_2)

    assert edge.total_attempts == 2
    assert len(edge.history) == 2
    assert [h["status"] for h in edge.history] == ["verified", "failed"]
    assert edge.latest_outcome == "failed"
    assert edge.success_rate == 50.0


def test_18_persistence_and_recovery_preserves_ordering():
    """Scenario 18: SQLite persistence round-trip preserves transition verifications and chronology."""
    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tf:
        db_path = tf.name

    try:
        req = RunRequest(url="http://app/#/")
        tc = TestCase(
            id="FUNC-ORDER-001",
            title="Ordering Test",
            transition_verifications=[
                TransitionVerificationResult(
                    source_state="http://app/#/A",
                    target_state="http://app/#/B",
                    action_type="click",
                    action_selector="#btn",
                    status="verified",
                    timestamp="2026-11-06T10:00:00Z",
                ),
                TransitionVerificationResult(
                    source_state="http://app/#/A",
                    target_state="http://app/#/B",
                    action_type="click",
                    action_selector="#btn",
                    status="failed",
                    timestamp="2026-11-06T10:05:00Z",
                ),
            ],
        )
        res = RunResult(request=req, run_id="run-order-723", test_cases=[tc])
        save_run(res, db_url=db_path)

        recovered_tcs = get_run_test_cases("run-order-723", db_url=db_path)
        assert len(recovered_tcs) == 1
        tvs = recovered_tcs[0].transition_verifications
        assert len(tvs) == 2
        assert tvs[0].status == "verified"
        assert tvs[0].timestamp == "2026-11-06T10:00:00Z"
        assert tvs[1].status == "failed"
        assert tvs[1].timestamp == "2026-11-06T10:05:00Z"
    finally:
        Path(db_path).unlink(missing_ok=True)
