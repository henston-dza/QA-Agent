"""Tests for Phase 7.2: State-Aware Transition Verification.

Covers all 20 required verification scenarios:
1. Successful navigation transition (VERIFIED)
2. Failed navigation transition (FAILED)
3. Same-URL transition with changed DOM state (VERIFIED)
4. Expected element appears (VERIFIED)
5. Expected element disappears (VERIFIED)
6. Expected text does not appear (FAILED)
7. Authentication state changes successfully (VERIFIED)
8. Conflicting authentication evidence (INCONCLUSIVE)
9. Unexpected session expiration (FAILED)
10. Intentional logout handled correctly (VERIFIED)
11. Multiple states on same URL resolve correctly without cross-contamination
12. Multiple context fingerprints with same auth remain distinct
13. Ambiguous target state does not receive arbitrary transition credit (INCONCLUSIVE)
14. Failed transitions do not count as verified coverage
15. Blocked actions do not count as verified transitions
16. Duplicate observations do not inflate coverage
17. Transition evidence survives SQLite persistence and recovery
18. JSON report includes transition verification breakdown
19. HTML report escapes dynamic evidence safely
20. Existing Phase 6.5 adaptive prioritizer remains unchanged
"""
import html
import json
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from qa_agent.core.models import (
    Credentials,
    FunctionalAction,
    InteractionEdge,
    InteractionNode,
    PrioritizationScore,
    RunRequest,
    RunResult,
    StepResult,
    TestCase,
    TransitionVerificationResult,
)
from qa_agent.core.database import save_run, get_run_test_cases, get_run_record
from qa_agent.logic.coverage import (
    InteractionGraph,
    build_interaction_graph,
    calculate_coverage_metrics,
    STATUS_PRECEDENCE,
)
from qa_agent.logic.transition_verifier import (
    TransitionStatus,
    TransitionVerifier,
)
from qa_agent.logic.state_intelligence import (
    compute_state_fingerprint,
    format_node_id,
    extract_node_url,
    canonical_state_url,
)
from qa_agent.exports.reporting import _html_report, _write_coverage_csv
from qa_agent.logic.adaptive_prioritizer import AdaptivePrioritizer, PrioritizedCandidate


@pytest.fixture
def base_url():
    return "http://localhost:3001"


@pytest.fixture
def verifier(base_url):
    return TransitionVerifier(base_url=base_url, default_timeout_ms=1000)


def test_scenario_01_successful_navigation_transition(verifier, base_url):
    """Scenario 1: Successful navigation transition produces VERIFIED status."""
    source_state = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=root1",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "root1",
    }
    action = FunctionalAction(action="navigate", value=f"{base_url}/#/about")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/about"
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=source_state,
        action=action,
        page=mock_page,
        expected_target_url=f"{base_url}/#/about",
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "URL transition observed" in "; ".join(res.evidence)
    assert res.confidence >= 0.8


def test_scenario_02_failed_navigation_transition(verifier, base_url):
    """Scenario 2: Failed navigation transition produces FAILED status."""
    source_state = {
        "node_id": f"{base_url}/#/search::auth=anonymous::fp=s1",
        "url": f"{base_url}/#/search",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "s1",
    }
    action = FunctionalAction(
        action="navigate",
        value=f"{base_url}/#/profile",
        expected=f"route:{base_url}/#/profile",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/search"  # Did not navigate
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=source_state,
        action=action,
        page=mock_page,
        expected_target_url=f"{base_url}/#/profile",
    )
    assert res.status == TransitionStatus.FAILED
    assert "Expected URL" in res.reason


def test_scenario_03_same_url_transition_with_changed_dom_state(verifier, base_url):
    """Scenario 3: Same-URL transition with changed DOM state produces VERIFIED status."""
    source_state = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=nodialog",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "nodialog",
    }
    action = FunctionalAction(action="click", selector="button#open-modal")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/"

    def mock_loc(sel):
        loc = MagicMock()
        # Mat-dialog-container is visible
        if "mat-dialog-container" in sel or "role='dialog'" in sel:
            loc.first.is_visible.return_value = True
        else:
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = ["dialog_open"]

    res = verifier.verify_transition(
        source_state=source_state,
        action=action,
        page=mock_page,
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "context flags changed" in "; ".join(res.evidence).lower()
    assert "dialog_open" in res.observed_postconditions or any("dialog_open" in ev for ev in res.evidence)


def test_scenario_04_expected_element_appears(verifier, base_url):
    """Scenario 4: Expected element appears produces VERIFIED status."""
    source_state = {
        "node_id": f"{base_url}/#/basket::auth=anonymous::fp=b1",
        "url": f"{base_url}/#/basket",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "b1",
    }
    action = FunctionalAction(
        action="click",
        selector="button#checkout",
        expected="element_visible:#checkout-summary",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/basket"

    def mock_loc(sel):
        loc = MagicMock()
        if sel == "#checkout-summary":
            loc.first.is_visible.return_value = True
        else:
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=source_state,
        action=action,
        page=mock_page,
        expected_postconditions=["element_visible:#checkout-summary"],
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "element_visible:#checkout-summary" in res.observed_postconditions


def test_scenario_05_expected_element_disappears(verifier, base_url):
    """Scenario 5: Expected element disappears produces VERIFIED status."""
    source_state = {
        "node_id": f"{base_url}/#/::auth=anonymous::fp=banner",
        "url": f"{base_url}/#/",
        "auth_status": "anonymous",
        "context_flags": ["banner_present"],
        "state_fingerprint": "banner",
    }
    action = FunctionalAction(
        action="click",
        selector="button.close-cookie-banner",
        expected="element_hidden:.cookie-banner",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/"

    def mock_loc(sel):
        loc = MagicMock()
        if ".cookie-banner" in sel:
            loc.first.is_visible.return_value = False
        else:
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=source_state,
        action=action,
        page=mock_page,
        expected_postconditions=["element_hidden:.cookie-banner"],
    )
    assert res.status == TransitionStatus.VERIFIED
    assert "element_hidden:.cookie-banner" in res.observed_postconditions


def test_scenario_06_expected_text_does_not_appear(verifier, base_url):
    """Scenario 6: Expected text does not appear produces FAILED status."""
    source_state = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=l1",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "l1",
    }
    action = FunctionalAction(
        action="click",
        selector="button#loginButton",
        expected="text_visible:Welcome Admin",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/login"

    def mock_loc(sel):
        loc = MagicMock()
        loc.first.is_visible.return_value = False
        loc.first.text_content.return_value = "Invalid email or password."
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = "Invalid email or password."

    res = verifier.verify_transition(
        source_state=source_state,
        action=action,
        page=mock_page,
        expected_postconditions=["text_visible:Welcome Admin"],
    )
    assert res.status == TransitionStatus.FAILED
    assert "Expected text" in res.reason


def test_scenario_07_authentication_state_changes_successfully(verifier, base_url):
    """Scenario 7: Authentication state changes successfully produces VERIFIED status."""
    source_state = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=l0",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "l0",
    }
    action = FunctionalAction(action="click", selector="button#loginButton")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/"

    creds = Credentials(
        username="admin@juice-sh.op",
        password="adminPassword123",
        authenticated_selector="#navbarAccount",
    )

    def mock_loc(sel):
        loc = MagicMock()
        if sel == "#navbarAccount":
            loc.first.is_visible.return_value = True
        else:
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = []

    res = verifier.verify_transition(
        source_state=source_state,
        action=action,
        page=mock_page,
        credentials=creds,
        was_authenticated=False,
    )
    assert res.status == TransitionStatus.VERIFIED
    assert any("authenticated" in ev.lower() for ev in res.evidence)


def test_scenario_08_conflicting_authentication_evidence(verifier, base_url):
    """Scenario 8: Conflicting authentication evidence produces INCONCLUSIVE status."""
    source_state = {
        "node_id": f"{base_url}/#/login::auth=anonymous::fp=l1",
        "url": f"{base_url}/#/login",
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "l1",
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

    # Configure conflicting signals: selector is visible (passed) but cookie is missing (failed)
    creds = Credentials(
        username="u",
        password="p",
        authenticated_selector="button#logout",
        session_cookie_name="auth_token",
    )
    res = verifier.verify_transition(
        source_state=source_state,
        action=action,
        page=mock_page,
        credentials=creds,
        context=mock_context,
        was_authenticated=False,
    )
    assert res.status == TransitionStatus.INCONCLUSIVE
    assert "conflicting" in "; ".join(res.evidence).lower() or "conflicting" in res.reason.lower()


def test_scenario_09_unexpected_session_expiration(verifier, base_url):
    """Scenario 9: Unexpected session expiration produces FAILED status."""
    source_state = {
        "node_id": f"{base_url}/#/orders::auth=authenticated::fp=ord1",
        "url": f"{base_url}/#/orders",
        "auth_status": "authenticated",
        "context_flags": [],
        "state_fingerprint": "ord1",
    }
    action = FunctionalAction(action="click", selector="button.view-order-details")
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/login"  # Expired and redirected to login

    creds = Credentials(username="u", password="p", authenticated_selector="#navbarLogout")

    def mock_loc(sel):
        loc = MagicMock()
        if sel in ("button#loginButton", "input#email"):
            loc.first.is_visible.return_value = True
        else:
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = ["dialog_open"]

    res = verifier.verify_transition(
        source_state=source_state,
        action=action,
        page=mock_page,
        credentials=creds,
        was_authenticated=True,
    )
    assert res.status == TransitionStatus.FAILED
    assert "session expired" in res.reason.lower()


def test_scenario_10_intentional_logout_handled_correctly(verifier, base_url):
    """Scenario 10: Intentional logout produces VERIFIED status rather than session failure."""
    source_state = {
        "node_id": f"{base_url}/#/::auth=authenticated::fp=auth_root",
        "url": f"{base_url}/#/",
        "auth_status": "authenticated",
        "context_flags": [],
        "state_fingerprint": "auth_root",
    }
    action = FunctionalAction(
        action="click",
        selector="button#navbarLogout",
        description="User intentional logout",
    )
    mock_page = MagicMock()
    mock_page.url = f"{base_url}/#/login"

    def mock_loc(sel):
        loc = MagicMock()
        if sel == "button#loginButton":
            loc.first.is_visible.return_value = True
        else:
            loc.first.is_visible.return_value = False
        return loc

    mock_page.locator.side_effect = mock_loc
    mock_page.evaluate.return_value = ["dialog_open"]

    res = verifier.verify_transition(
        source_state=source_state,
        action=action,
        page=mock_page,
        was_authenticated=True,
    )
    assert res.status == TransitionStatus.VERIFIED
    assert any("logout" in ev.lower() or "anonymous" in ev.lower() for ev in res.evidence)


def test_scenario_11_multiple_states_on_same_url_remain_distinct(base_url):
    """Scenario 11: Multiple states on the same URL resolve correctly without cross-contamination."""
    url = f"{base_url}/#/products"
    fp_anon = compute_state_fingerprint(url, "anonymous", [], base_url)
    fp_auth = compute_state_fingerprint(url, "authenticated", ["cart_non_empty"], base_url)

    node_anon_id = format_node_id(url, "anonymous", fp_anon, base_url)
    node_auth_id = format_node_id(url, "authenticated", fp_auth, base_url)

    assert node_anon_id != node_auth_id

    nodes = {
        node_anon_id: InteractionNode(id=node_anon_id, url=url, auth_status="anonymous", visited=False),
        node_auth_id: InteractionNode(id=node_auth_id, url=url, auth_status="authenticated", visited=False),
    }

    edge = InteractionEdge(
        id=f"{node_anon_id}->{node_auth_id}:click:login",
        source=node_anon_id,
        target=node_auth_id,
        trigger_action="click",
        status="verified",
    )
    edges = {edge.id: edge}

    # Updating anon does not touch auth
    nodes[node_anon_id].visited = True
    assert nodes[node_anon_id].visited is True
    assert nodes[node_auth_id].visited is False


def test_scenario_12_multiple_context_fingerprints_remain_distinct(base_url):
    """Scenario 12: Multiple context fingerprints with the same auth status remain distinct."""
    url = f"{base_url}/#/"
    fp_clean = compute_state_fingerprint(url, "anonymous", [], base_url)
    fp_dialog = compute_state_fingerprint(url, "anonymous", ["dialog_open"], base_url)
    fp_banner = compute_state_fingerprint(url, "anonymous", ["banner_present"], base_url)

    assert fp_clean != fp_dialog
    assert fp_dialog != fp_banner

    id_clean = format_node_id(url, "anonymous", fp_clean, base_url)
    id_dialog = format_node_id(url, "anonymous", fp_dialog, base_url)
    id_banner = format_node_id(url, "anonymous", fp_banner, base_url)

    assert len({id_clean, id_dialog, id_banner}) == 3


def test_scenario_13_ambiguous_target_state_inconclusive(verifier, base_url):
    """Scenario 13: Ambiguous target state candidates produce INCONCLUSIVE transition status."""
    url = f"{base_url}/#/"
    source_state = {
        "node_id": f"{url}::auth=anonymous::fp=f0",
        "url": url,
        "auth_status": "anonymous",
        "context_flags": [],
        "state_fingerprint": "f0",
    }
    action = FunctionalAction(action="click", selector="button.open-something")
    mock_page = MagicMock()
    mock_page.url = url
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.evaluate.return_value = []

    cand1 = f"{url}::auth=anonymous::fp=cand1"
    cand2 = f"{url}::auth=anonymous::fp=cand2"

    res = verifier.verify_transition(
        source_state=source_state,
        action=action,
        page=mock_page,
        candidate_target_nodes=[cand1, cand2],
    )
    assert res.status == TransitionStatus.INCONCLUSIVE
    assert "ambiguous" in res.reason.lower() or "no observable state change" in res.reason.lower()


def test_scenario_14_failed_transitions_do_not_count_as_verified(base_url):
    """Scenario 14: Failed transitions do not inflate verified transition coverage."""
    url = f"{base_url}/#/"
    node = InteractionNode(id=url, url=url)
    edges = {
        "e1": InteractionEdge(id="e1", source=url, target=f"{url}about", status="failed", trigger_action="navigate"),
        "e2": InteractionEdge(id="e2", source=url, target=f"{url}contact", status="untested", trigger_action="navigate"),
    }
    metrics = calculate_coverage_metrics({url: node}, edges, [])

    assert metrics["verified_transitions"] == 0
    assert metrics["failed_transitions"] == 1
    assert metrics["attempted_transitions"] == 1
    assert metrics["transition_coverage_pct"] == 0.0
    assert metrics["transition_verification_rate_pct"] == 0.0


def test_scenario_15_blocked_actions_do_not_count_as_verified(base_url):
    """Scenario 15: Blocked actions are strictly excluded from verified transitions and verification rate denominator."""
    url = f"{base_url}/#/"
    node = InteractionNode(id=url, url=url)
    edges = {
        "e1": InteractionEdge(id="e1", source=url, target=f"{url}pay", status="blocked", trigger_action="click"),
        "e2": InteractionEdge(id="e2", source=url, target=f"{url}admin", status="untested", trigger_action="navigate"),
    }
    metrics = calculate_coverage_metrics({url: node}, edges, [])

    assert metrics["verified_transitions"] == 0
    assert metrics["blocked_transitions"] == 1
    assert metrics["attempted_transitions"] == 0
    assert metrics["transition_coverage_pct"] == 0.0
    assert metrics["transition_verification_rate_pct"] == 0.0


def test_scenario_16_duplicate_observations_do_not_inflate_coverage(base_url):
    """Scenario 16: Duplicate observations do not inflate transition or element coverage."""
    url = f"{base_url}/#/"
    node = InteractionNode(
        id=url,
        url=url,
        interactive_elements=[{"tag": "button", "id": "btn1", "selector": "#btn1"}],
    )
    # Two identical passing tests exercising the exact same transition and element
    tc1 = TestCase(
        id="TC1",
        title="Test 1",
        category="general",
        status="passed",
        page_url=url,
        actions=[FunctionalAction(action="click", selector="#btn1")],
        step_results=[StepResult(1, "Click btn", "click", "Success", "Passed", "passed", 10.0)],
        transition_verifications=[
            TransitionVerificationResult(
                source_state=url,
                target_state=f"{url}page2",
                action_type="click",
                action_selector="#btn1",
                status="verified",
                confidence=1.0,
                evidence=["Verified"],
                step_index=1,
            )
        ],
    )
    tc2 = TestCase(
        id="TC2",
        title="Test 2",
        category="general",
        status="passed",
        page_url=url,
        actions=[FunctionalAction(action="click", selector="#btn1")],
        step_results=[StepResult(1, "Click btn", "click", "Success", "Passed", "passed", 10.0)],
        transition_verifications=[
            TransitionVerificationResult(
                source_state=url,
                target_state=f"{url}page2",
                action_type="click",
                action_selector="#btn1",
                status="verified",
                confidence=1.0,
                evidence=["Verified"],
                step_index=1,
            )
        ],
    )

    graph = build_interaction_graph([MagicMock(url=url, interactive_elements=[{"tag": "button", "id": "btn1", "selector": "#btn1"}])], [tc1, tc2], base_url=base_url)
    metrics = calculate_coverage_metrics(graph.nodes, graph.edges, [tc1, tc2])

    # Distinct transitions must be 1, verified must be 1
    matching_edges = [e for e in graph.edges.values() if e.trigger_element == "#btn1"]
    assert len(matching_edges) == 1
    assert matching_edges[0].status == "verified"
    assert metrics["verified_transitions"] == 1


def test_scenario_17_sqlite_persistence_and_recovery(base_url):
    """Scenario 17: Transition verification evidence survives SQLite persistence and recovery."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = str(Path(tmp_dir) / "test_persist.sqlite")
        run_id = "RUN-7-2-TEST"

        tv = TransitionVerificationResult(
            source_state=f"{base_url}/#/",
            target_state=f"{base_url}/#/about",
            action_type="navigate",
            action_selector="",
            status="verified",
            confidence=0.95,
            evidence=["URL changed from / to /about", "Context clean"],
            reason="",
            step_index=1,
            transition_id=f"{run_id}_step_1",
        )

        tc = TestCase(
            id="TC-PERSIST-1",
            title="Persist Transition Verification",
            category="navigation",
            status="passed",
            page_url=f"{base_url}/#/",
            actions=[FunctionalAction(action="navigate", value=f"{base_url}/#/about")],
            step_results=[StepResult(1, "Nav", "navigate", "about", "about", "passed", 12.0)],
            transition_verifications=[tv],
        )

        run = RunResult(
            run_id=run_id,
            request=RunRequest(url=base_url, application_name="Juice Shop"),
            status="passed",
            test_cases=[tc],
            coverage={"verified_transitions": 1, "attempted_transitions": 1},
        )

        save_run(run, db_url=db_path)
        loaded_tests = get_run_test_cases(run_id, db_url=db_path)

        assert len(loaded_tests) == 1
        loaded_tc = loaded_tests[0]
        assert len(loaded_tc.transition_verifications) == 1
        loaded_tv = loaded_tc.transition_verifications[0]
        assert loaded_tv.status == "verified"
        assert loaded_tv.source_state == f"{base_url}/#/"
        assert loaded_tv.target_state == f"{base_url}/#/about"
        assert loaded_tv.action_type == "navigate"
        assert "URL changed from / to /about" in loaded_tv.evidence


def test_scenario_18_json_report_transition_breakdown(base_url):
    """Scenario 18: Coverage metrics and JSON report include full transition verification breakdown."""
    url = f"{base_url}/#/"
    node = InteractionNode(id=url, url=url)
    edges = {
        "e_v": InteractionEdge(id="e_v", source=url, target=f"{url}1", status="verified", trigger_action="click"),
        "e_f": InteractionEdge(id="e_f", source=url, target=f"{url}2", status="failed", trigger_action="click"),
        "e_i": InteractionEdge(id="e_i", source=url, target=f"{url}3", status="inconclusive", trigger_action="click"),
        "e_u": InteractionEdge(id="e_u", source=url, target=f"{url}4", status="unexpected_transition", trigger_action="click"),
        "e_b": InteractionEdge(id="e_b", source=url, target=f"{url}5", status="blocked", trigger_action="click"),
        "e_ut": InteractionEdge(id="e_ut", source=url, target=f"{url}6", status="untested", trigger_action="click"),
    }
    metrics = calculate_coverage_metrics({url: node}, edges, [])

    # Check invariants
    assert metrics["discovered_transitions"] == 6
    assert metrics["verified_transitions"] == 1
    assert metrics["failed_transitions"] == 1
    assert metrics["inconclusive_transitions"] == 1
    assert metrics["unexpected_transitions"] == 1
    assert metrics["blocked_transitions"] == 1
    assert metrics["untested_transitions"] == 1
    assert metrics["attempted_transitions"] == 4  # verified + failed + inconclusive + unexpected
    # Verification rate: 1 / 4 = 25.0%
    assert metrics["transition_verification_rate_pct"] == 25.0

    # JSON serialization
    serialized = json.dumps(metrics)
    deserialized = json.loads(serialized)
    assert deserialized["inconclusive_transitions"] == 1
    assert deserialized["unexpected_transitions"] == 1
    assert deserialized["transition_verification_rate_pct"] == 25.0


def test_scenario_19_html_report_escapes_dynamic_evidence(base_url):
    """Scenario 19: HTML report escapes dynamic evidence strings safely without XSS risk."""
    malicious_evidence = "<script>alert('xss_exploit')</script>"
    malicious_reason = "<img src=x onerror=alert('xss_img')>"

    edges = [
        {
            "id": "e_malicious",
            "source": f"{base_url}/#/",
            "target": f"{base_url}/#/xss",
            "trigger_action": "click",
            "trigger_label": "XSS Button",
            "status": "failed",
            "evidence": f"{malicious_evidence} (Reason: {malicious_reason})",
        }
    ]

    cov = {
        "metrics": {
            "discovered_transitions": 1,
            "attempted_transitions": 1,
            "verified_transitions": 0,
            "failed_transitions": 1,
            "blocked_transitions": 0,
            "inconclusive_transitions": 0,
            "unexpected_transitions": 0,
            "untested_transitions": 0,
            "transition_verification_rate_pct": 0.0,
            "disclaimer": "Safety test",
        },
        "edges": edges,
        "nodes": [],
        "incremental_gains": [],
        "gaps": [],
        "recommendations": [],
    }

    run = RunResult(
        run_id="RUN-XSS-TEST",
        request=RunRequest(url=base_url, application_name="Juice Shop"),
        status="passed",
        pages=[],
        findings=[],
        accessibility_score=100.0,
        metrics={},
        test_cases=[],
        coverage=cov,
    )
    html_out = _html_report(run)

    # Raw script or img tags MUST NOT exist in HTML
    assert "<script>alert('xss_exploit')</script>" not in html_out
    assert "<img src=x onerror=alert('xss_img')>" not in html_out
    # Must be HTML escaped
    assert "&lt;script&gt;alert(&#x27;xss_exploit&#x27;)&lt;/script&gt;" in html_out or "&lt;script&gt;" in html_out


def test_scenario_20_adaptive_prioritizer_unchanged(base_url):
    """Scenario 20: Existing Phase 6.5 adaptive prioritization scoring remains fully backward-compatible."""
    prioritizer = AdaptivePrioritizer(target_origin=base_url)

    tc = TestCase(
        id="FUNC-TEST-PRIO",
        title="Candidate Test for Prioritization",
        category="search",
        priority="High",
        actions=[FunctionalAction(action="fill", selector="input#search", value="apple")],
    )

    candidate = prioritizer.score_candidate(
        test_case=tc,
        run_id="RUN-PRIO-1",
        iteration=1,
    )

    assert isinstance(candidate, PrioritizedCandidate)
    assert isinstance(candidate.score, PrioritizationScore)
    assert candidate.score.total_score >= 0.0
    assert candidate.score.risk_score >= 0.0
    assert candidate.score.explanation != ""
