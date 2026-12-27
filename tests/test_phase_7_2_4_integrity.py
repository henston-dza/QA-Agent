"""Phase 7.2.4 Integrity Test Suite.

Covers:
Finding 1: Stale Authentication Rejection Evidence (pre-action baseline, freshness, anonymous state requirement).
Finding 2: Chronological Timestamp Integrity (UTC normalization, offset comparisons, ambiguous outcomes, legacy records).
Finding 3: Canonical Attempt Deduplication (stable ID, step/retry disambiguation, status invariance, mathematical accuracy).
"""
from __future__ import annotations

from datetime import datetime, timezone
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
    StepResult,
    TestCase,
    TransitionVerificationResult,
    parse_iso_utc,
)
from qa_agent.logic.coverage import build_interaction_graph, calculate_coverage_metrics
from qa_agent.logic.transition_verifier import TransitionStatus, TransitionVerifier
from qa_agent.logic.state_intelligence import (
    AUTH_ERROR_SELECTORS,
    AUTH_REJECTION_KEYWORDS,
    canonical_state_url,
    classify_authentication_state,
    format_node_id,
)


@pytest.fixture
def base_url():
    return "http://localhost:3001"


@pytest.fixture
def verifier(base_url):
    return TransitionVerifier(base_url=base_url)


# ===========================================================================
# PART 1: Stale Authentication Rejection Evidence (Finding 1)
# ===========================================================================

def test_01_no_previous_error_new_rejection_appears_verified(verifier, base_url):
    """Scenario 1: No previous error, fresh rejection appears -> VERIFIED."""
    src = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
        "rejection_indicators": [],  # Clean baseline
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
    assert any("rejection" in ev.lower() for ev in res.evidence)


def test_02_previous_rejection_unchanged_submission_noop_fails(verifier, base_url):
    """Scenario 2: Previous rejection remains unchanged, submission was a no-op -> FAILED."""
    stale_error = "invalid email or password."
    src = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
        "rejection_indicators": [stale_error],  # Existing error before action
    }
    action = FunctionalAction(
        action="click",
        selector="button#loginButton",
        description="Submit invalid credentials again (no-op)",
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
    assert res.status == TransitionStatus.FAILED
    assert "stale" in res.reason.lower()


def test_03_previous_rejection_disappears_and_new_rejection_appears_verified(verifier, base_url):
    """Scenario 3: Previous rejection disappears and new rejection appears -> VERIFIED."""
    src = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
        "rejection_indicators": ["username is required"],  # Old error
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


def test_04_unrelated_banner_appears_fails(verifier, base_url):
    """Scenario 4: Unrelated cookie banner appears without rejection semantics -> FAILED."""
    src = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
        "rejection_indicators": [],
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
        if "banner" in sel or "cookie" in sel or "[role='alert']" in sel:
            loc.count.return_value = 1
            loc.first.is_visible.return_value = True
            loc.first.text_content.return_value = "We use cookies to improve your user experience."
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
    assert "no error feedback" in res.reason.lower()


def test_05_generic_alert_without_rejection_semantics_fails(verifier, base_url):
    """Scenario 5: Generic alert without rejection semantics -> FAILED."""
    src = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
        "rejection_indicators": [],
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
        if sel == "[role='alert']":
            loc.count.return_value = 1
            loc.first.is_visible.return_value = True
            loc.first.text_content.return_value = "System notification: maintenance scheduled tonight at 11 PM."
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
    assert res.status == TransitionStatus.FAILED
    assert "no error feedback" in res.reason.lower()


def test_06_conflicting_authentication_signals_inconclusive(verifier, base_url):
    """Scenario 6: Conflicting authentication signals produce INCONCLUSIVE."""
    src = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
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
        # Both error banner AND authenticated selector are visible -> contradiction!
        if sel in (".error", "[role='alert']"):
            loc.count.return_value = 1
            loc.first.is_visible.return_value = True
            loc.first.text_content.return_value = "Invalid email or password."
        elif sel == "#navbarLogout":
            loc.count.return_value = 1
            loc.first.is_visible.return_value = True
        else:
            loc.count.return_value = 0
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    # evaluate returns presence of session token
    mock_page.evaluate.return_value = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.token"

    creds = Credentials(
        username="user@example.test",
        password="badpassword",
        authenticated_selector="#navbarLogout",
        auth_token_key="token",
    )

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        credentials=creds,
        expected_postconditions=["auth_status:anonymous", "login_rejected"],
    )
    assert res.status == TransitionStatus.INCONCLUSIVE
    assert "conflicting" in res.reason.lower()


def test_07_valid_login_remains_verified(verifier, base_url):
    """Scenario 7: Valid login transitions to authenticated state cleanly -> VERIFIED."""
    src = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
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
        if sel == "#navbarLogout":
            loc.count.return_value = 1
            loc.first.is_visible.return_value = True
        else:
            loc.count.return_value = 0
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = "eyJhbGciOi..."

    creds = Credentials(
        username="valid@example.test",
        password="ValidPassword123!",
        authenticated_selector="#navbarLogout",
    )

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        credentials=creds,
        expected_postconditions=["auth_status:authenticated"],
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "auth_status:authenticated" in res.observed_postconditions


def test_08_logout_remains_verified(verifier, base_url):
    """Scenario 8: Logout cleanly transitions from authenticated to anonymous -> VERIFIED."""
    src = {
        "node_id": f"{base_url}/#::auth=authenticated::fp=f1",
        "url": f"{base_url}/#/",
        "auth_status": "authenticated",
        "context_flags": [],
    }
    action = FunctionalAction(
        action="click",
        selector="#navbarLogoutButton",
        description="Click logout",
        expected="auth_status:anonymous",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/login"

    def mock_loc(sel):
        loc = MagicMock()
        if sel in ("button#loginButton", "button#navbarLogin", "a[href*='login']"):
            loc.count.return_value = 1
            loc.first.is_visible.return_value = True
        else:
            loc.count.return_value = 0
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = None

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        was_authenticated=True,
        expected_postconditions=["auth_status:anonymous"],
    )
    assert res.status == TransitionStatus.VERIFIED
    assert any("logout" in ev.lower() or "auth changed" in ev.lower() or "anonymous" in ev.lower() for ev in res.evidence)


def test_09_extensible_application_rejection_selectors_and_keywords(verifier, base_url):
    """Scenario 9: Extensible rejection detection across different UI frameworks (.alert-danger, .toast-error)."""
    src = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
        "rejection_indicators": [],
    }
    action = FunctionalAction(
        action="click",
        selector="button.btn-primary",
        description="Submit credentials",
        expected="login_rejected",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/login"

    def mock_loc(sel):
        loc = MagicMock()
        if sel in (".alert-danger", ".notification-error", ".toast-error"):
            loc.count.return_value = 1
            loc.first.is_visible.return_value = True
            loc.first.text_content.return_value = "Access Denied: Bad credentials provided."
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
        expected_postconditions=["login_rejected"],
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "login_rejected" in res.observed_postconditions


def test_10_authenticated_state_with_rejection_expected_fails(verifier, base_url):
    """Scenario 10: State remains authenticated when login rejection was expected -> FAILED."""
    src = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=f0",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
    }
    action = FunctionalAction(
        action="click",
        selector="button#loginButton",
        expected="login_rejected",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/"

    def mock_loc(sel):
        loc = MagicMock()
        if sel == "#navbarLogout":
            loc.count.return_value = 1
            loc.first.is_visible.return_value = True
        else:
            loc.count.return_value = 0
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = "token_value"

    creds = Credentials(username="u", password="p", authenticated_selector="#navbarLogout")

    res = verifier.verify_transition(
        source_state=src,
        action=action,
        page=mock_page,
        credentials=creds,
        expected_postconditions=["login_rejected"],
    )
    assert res.status == TransitionStatus.FAILED
    assert "anonymous state" in res.reason.lower()


# ===========================================================================
# PART 2: Chronological Timestamp Integrity (Finding 2)
# ===========================================================================

def test_11_utc_and_non_utc_offsets_chronological_ordering():
    """Scenario 11: Non-UTC and UTC offsets compare by absolute UTC instant, not ISO string sort."""
    # A: 10:00:00+05:30 -> 04:30:00 UTC
    # B: 04:45:00Z       -> 04:45:00 UTC
    # In string sort: "10:00..." > "04:45..." (wrongly placing A after B).
    # In true UTC chronology: A (04:30Z) occurs BEFORE B (04:45Z).
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    # Add in reverse chronological order
    edge.record_attempt({"run_id": "r1", "test_id": "t1", "status": "failed", "timestamp": "2026-11-06T10:00:00+05:30"})
    edge.record_attempt({"run_id": "r2", "test_id": "t2", "status": "verified", "timestamp": "2026-11-06T04:45:00Z"})

    # History must sort chronologically: A then B
    assert [h["status"] for h in edge.history] == ["failed", "verified"]
    # Latest outcome must be B (verified), because 04:45:00Z > 04:30:00Z
    assert edge.latest_outcome == "verified"
    assert edge.status == "verified"


def test_12_identical_instant_different_timezone_representations():
    """Scenario 12: Identical instants with different representations normalize to same UTC instant."""
    # 10:15:00+05:30 == 04:45:00Z == 23:45:00-05:00 (prev day)
    dt1 = parse_iso_utc("2026-11-06T10:15:00+05:30")
    dt2 = parse_iso_utc("2026-11-06T04:45:00Z")
    assert dt1 == dt2
    assert dt1 == datetime(2026, 11, 6, 4, 45, 0, tzinfo=timezone.utc)

    edge = InteractionEdge(id="e1", source="s1", target="s2")
    edge.record_attempt({"run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:15:00+05:30"})
    edge.record_attempt({"run_id": "r2", "test_id": "t2", "status": "verified", "timestamp": "2026-11-06T04:45:00Z"})

    assert edge.total_attempts == 2
    assert edge.latest_outcome == "verified"


def test_13_conflicting_status_at_identical_instant_yields_inconclusive():
    """Scenario 13: Conflicting statuses at identical instant cannot establish chronological precedence."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")
    # One verified, one failed at the exact same instant
    edge.record_attempt({"run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:15:00+05:30"})
    edge.record_attempt({"run_id": "r2", "test_id": "t2", "status": "failed", "timestamp": "2026-11-06T04:45:00Z"})

    # Since neither is strictly later in time, latest outcome cannot falsely claim verified or failed
    assert edge.latest_outcome == "inconclusive"
    assert "ambiguous" in edge.evidence.lower()


def test_14_different_dates_and_naive_timestamps():
    """Scenario 14: Naive timestamps with verified UTC provenance are compared accurately across dates."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")
    # Naive timestamp on Nov 5 with verified UTC provenance
    edge.record_attempt({"run_id": "r1", "test_id": "t1", "status": "failed", "timestamp": "2026-11-05T23:00:00", "trusted_utc": True})
    # Non-UTC timestamp on Nov 6 (01:00:00-05:00 == 06:00:00Z)
    edge.record_attempt({"run_id": "r2", "test_id": "t2", "status": "verified", "timestamp": "2026-11-06T01:00:00-05:00"})

    assert [h["status"] for h in edge.history] == ["failed", "verified"]
    assert edge.latest_outcome == "verified"


def test_15_missing_and_malformed_timestamps_legacy_preservation():
    """Scenario 15: Missing and malformed timestamps mixed with timestamped records expose ambiguity."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")
    edge.record_attempt({"run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T12:00:00Z"})
    edge.record_attempt({"run_id": "r0", "test_id": "t0", "status": "failed", "timestamp": ""})  # Missing
    edge.record_attempt({"run_id": "rx", "test_id": "tx", "status": "inconclusive", "timestamp": "invalid_date_format"})  # Malformed

    assert edge.total_attempts == 3
    # When timestamped and un-timestamped coexist, relative order cannot be assumed -> ambiguous_mixed
    assert edge.chronology_certainty == "ambiguous_mixed"
    assert edge.latest_outcome == "inconclusive"


def test_16_all_missing_timestamps_preserves_arrival_ordering():
    """Scenario 16: When all records lack timestamps, legacy arrival ordering is preserved."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")
    edge.record_attempt({"run_id": "r1", "test_id": "t1", "status": "verified"})
    edge.record_attempt({"run_id": "r1", "test_id": "t2", "status": "failed"})
    edge.record_attempt({"run_id": "r1", "test_id": "t3", "status": "inconclusive"})

    assert [h["status"] for h in edge.history] == ["verified", "failed", "inconclusive"]
    assert edge.latest_outcome == "inconclusive"


def test_17_shuffled_multi_run_graph_reconstruction():
    """Scenario 17: Shuffled multi-run test records reconstruct edge history chronologically."""
    pages = [
        PageSnapshot(url="http://app/#/A", title="A"),
        PageSnapshot(url="http://app/#/B", title="B"),
    ]
    tc3 = TestCase(id="TC-3", title="Run 3", transition_verifications=[
        TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="verified", timestamp="2026-11-06T17:30:00+05:30")
    ])
    tc3.run_id = "run-3"

    tc1 = TestCase(id="TC-1", title="Run 1", transition_verifications=[
        TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="failed", timestamp="2026-11-06T10:00:00Z")
    ])
    tc1.run_id = "run-1"

    tc4 = TestCase(id="TC-4", title="Run 4", transition_verifications=[
        TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="verified", timestamp="2026-11-06T09:00:00-05:00")
    ])
    tc4.run_id = "run-4"

    tc2 = TestCase(id="TC-2", title="Run 2", transition_verifications=[
        TransitionVerificationResult(source_state="http://app/#/A", target_state="http://app/#/B", action_type="click", action_selector="#btn", status="inconclusive", timestamp="2026-11-06T11:00:00Z")
    ])
    tc2.run_id = "run-2"

    tcs = [tc3, tc1, tc4, tc2]
    graph = build_interaction_graph(pages=pages, test_cases=tcs)
    edge = list(graph.edges.values())[0]

    assert edge.total_attempts == 4
    # Chronological sequence: 10:00Z -> 11:00Z -> 12:00Z -> 14:00Z
    assert [h["run_id"] for h in edge.history] == ["run-1", "run-2", "run-3", "run-4"]
    assert edge.latest_outcome == "verified"
    assert edge.success_rate == 50.0  # 2 verified out of 4


def test_18_sqlite_persistence_and_recovery_preserves_normalized_chronology():
    """Scenario 18: SQLite persistence round-trip preserves transition verifications and chronology."""
    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tf:
        db_path = tf.name

    try:
        req = RunRequest(url="http://app/#/")
        tc1 = TestCase(
            id="FUNC-REC-001",
            title="Rec 1",
            transition_verifications=[
                TransitionVerificationResult(
                    source_state="http://app/#/A",
                    target_state="http://app/#/B",
                    action_type="click",
                    action_selector="#login",
                    status="failed",
                    timestamp="2026-11-06T10:00:00Z",
                )
            ],
        )
        tc1.run_id = "run-1"
        tc2 = TestCase(
            id="FUNC-REC-002",
            title="Rec 2",
            transition_verifications=[
                TransitionVerificationResult(
                    source_state="http://app/#/A",
                    target_state="http://app/#/B",
                    action_type="click",
                    action_selector="#login",
                    status="verified",
                    timestamp="2026-11-06T04:45:00Z",  # Earlier in time (04:45Z < 10:00Z)
                )
            ],
        )
        tc2.run_id = "run-2"
        run_res = RunResult(
            request=req,
            run_id="run-order-724",
            test_cases=[tc1, tc2],
        )
        save_run(run_res, db_url=db_path)

        recovered_tcs = get_run_test_cases("run-order-724", db_url=db_path)
        assert len(recovered_tcs) == 2

        graph = build_interaction_graph(
            pages=[PageSnapshot(url="http://app/#/A"), PageSnapshot(url="http://app/#/B")],
            test_cases=recovered_tcs,
        )
        edge = list(graph.edges.values())[0]
        # tc2 (04:45Z) must sort before tc1 (10:00Z)
        assert [h["status"] for h in edge.history] == ["verified", "failed"]
        assert edge.latest_outcome == "failed"
    finally:
        Path(db_path).unlink(missing_ok=True)


# ===========================================================================
# PART 3: Canonical Attempt Deduplication (Finding 3)
# ===========================================================================

def test_19_stable_attempt_id_deduplication():
    """Scenario 19: Prefer stable attempt_id; exact same attempt is not recorded twice."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    att_1 = {"attempt_id": "att-001", "run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"}
    att_duplicate = {"attempt_id": "att-001", "run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"}

    edge.record_attempt(att_1)
    edge.record_attempt(att_duplicate)

    assert edge.total_attempts == 1
    assert len(edge.history) == 1
    assert edge.success_rate == 100.0


def test_20_status_difference_does_not_create_duplicate():
    """Scenario 20: Differences in status do NOT create duplicate records for the same execution attempt."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    # Initial failed execution attempt
    att_initial = {
        "attempt_id": "att-002",
        "run_id": "r1",
        "test_id": "t1",
        "status": "failed",
        "timestamp": "2026-11-06T10:00:00Z",
    }
    # Re-analyzed / updated outcome for the SAME attempt ID
    att_updated = {
        "attempt_id": "att-002",
        "run_id": "r1",
        "test_id": "t1",
        "status": "verified",
        "timestamp": "2026-11-06T10:00:00Z",
    }

    edge.record_attempt(att_initial)
    edge.record_attempt(att_updated)

    # Must NOT create a duplicate attempt
    assert edge.total_attempts == 1
    assert len(edge.history) == 1


def test_21_step_index_disambiguates_multiple_attempts_in_same_run_test():
    """Scenario 21: Execution step identifier preserves distinct legitimate steps in same run and test."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    step_1 = {"run_id": "r1", "test_id": "t1", "step_index": 1, "status": "verified", "timestamp": "2026-11-06T10:00:00Z"}
    step_2 = {"run_id": "r1", "test_id": "t1", "step_index": 2, "status": "verified", "timestamp": "2026-11-06T10:00:05Z"}

    edge.record_attempt(step_1)
    edge.record_attempt(step_2)

    assert edge.total_attempts == 2
    assert [h["step_index"] for h in edge.history] == [1, 2]
    assert edge.success_rate == 100.0


def test_22_retry_count_preserves_distinct_retries():
    """Scenario 22: Retry count preserves distinct legitimate retries in same run, test, and step."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    retry_0 = {"run_id": "r1", "test_id": "t1", "step_index": 3, "retry_count": 0, "status": "failed", "timestamp": "2026-11-06T10:00:00Z"}
    retry_1 = {"run_id": "r1", "test_id": "t1", "step_index": 3, "retry_count": 1, "status": "verified", "timestamp": "2026-11-06T10:00:05Z"}

    edge.record_attempt(retry_0)
    edge.record_attempt(retry_1)

    assert edge.total_attempts == 2
    assert edge.successful_attempts == 1
    assert edge.failed_attempts == 1
    assert edge.success_rate == 50.0
    assert edge.latest_outcome == "verified"


def test_23_timestamp_difference_preserves_retries_without_explicit_retry_index():
    """Scenario 23: Distinct timestamps preserve retries even when retry_count is not provided."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    attempt_a = {"run_id": "r1", "test_id": "t1", "status": "failed", "timestamp": "2026-11-06T10:00:00Z"}
    attempt_b = {"run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:10Z"}

    edge.record_attempt(attempt_a)
    edge.record_attempt(attempt_b)

    assert edge.total_attempts == 2
    assert edge.latest_outcome == "verified"
    assert edge.success_rate == 50.0


def test_24_accurate_historical_success_rate_with_deduplication_and_retries():
    """Scenario 24: Historical success rate remains mathematically accurate with deduplication and retries."""
    edge = InteractionEdge(id="e1", source="s1", target="s2")

    # 1. First execution in run 1: verified
    edge.record_attempt({"attempt_id": "a1", "run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"})
    # Duplicate of a1 (re-read from storage) -> ignored
    edge.record_attempt({"attempt_id": "a1", "run_id": "r1", "test_id": "t1", "status": "verified", "timestamp": "2026-11-06T10:00:00Z"})

    # 2. Step in run 2, retry 0: failed
    edge.record_attempt({"attempt_id": "a2_0", "run_id": "r2", "test_id": "t2", "status": "failed", "timestamp": "2026-11-06T10:05:00Z"})
    # 3. Step in run 2, retry 1: verified
    edge.record_attempt({"attempt_id": "a2_1", "run_id": "r2", "test_id": "t2", "status": "verified", "timestamp": "2026-11-06T10:05:05Z"})

    # 4. Step in run 3: inconclusive
    edge.record_attempt({"attempt_id": "a3", "run_id": "r3", "test_id": "t3", "status": "inconclusive", "timestamp": "2026-11-06T10:10:00Z"})

    # Total attempts = 4 (a1, a2_0, a2_1, a3)
    assert edge.total_attempts == 4
    assert edge.successful_attempts == 2
    assert edge.failed_attempts == 1
    assert edge.inconclusive_attempts == 1
    assert edge.success_rate == 50.0
    assert edge.latest_outcome == "inconclusive"
