"""Comprehensive regression test suite for Phase 7.1.4 remediation.

Covers:
- AUD-01: StateNodeId equality and hashing contract
- AUD-02: InteractionNodeDict exact membership and ambiguous bare-URL policy
- AUD-02: Production build_interaction_graph multi-state coexistence and edge linking
- AUD-02: Adaptive engine candidate pool element matching and dynamic discovery
- AUD-03: Authentication contradiction handling with error banner and storage token
- AUD-04: Session expiration intent detection strictly from current_action
- Technical Debt A: SQLite persistence error visibility and dataclass serialization
- Technical Debt B: ApplicationState deferred abstraction integrity
- Technical Debt C: Sync and async DOM context flag extraction
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock

from qa_agent.core.database import DatabaseQueryError, save_run
from qa_agent.core.models import (
    ApplicationState,
    CoverageReport,
    Credentials,
    Finding,
    FunctionalAction,
    InteractionEdge,
    InteractionNode,
    PageSnapshot,
    RunRequest,
    RunResult,
    Severity,
    TestCase,
)
from qa_agent.logic.adaptive_engine import AdaptiveExecutionEngine
from qa_agent.logic.coverage import (
    InteractionGraph,
    build_interaction_graph,
    calculate_coverage_metrics,
)
from qa_agent.logic.state_intelligence import (
    AmbiguousNodeLookupError,
    AuthClassification,
    InteractionNodeDict,
    StateNodeId,
    async_extract_dom_context_flags,
    evaluate_application_state,
    canonical_state_url,
    classify_authentication_state,
    compute_state_fingerprint,
    detect_session_expiration,
    extract_dom_context_flags,
    extract_node_url,
    format_node_id,
    is_legacy_node_id,
)


class TestAUD01StateNodeIdEqualityAndHashing(unittest.TestCase):
    """Test AUD-01: StateNodeId strict Python equality and hashing contract."""

    def test_mandatory_state_node_id_assertions(self):
        """Mandatory assertions from AUD-01 specification."""
        anonymous = StateNodeId("/search::auth=anonymous::fp=abc")
        authenticated = StateNodeId("/search::auth=authenticated::fp=def")
        unknown = StateNodeId("/search::auth=unknown::fp=ghi")

        # Distinct states MUST NOT compare equal
        self.assertNotEqual(anonymous, authenticated)
        self.assertNotEqual(anonymous, unknown)
        self.assertNotEqual(authenticated, unknown)

        # Identical state IDs compare equal
        self.assertEqual(anonymous, StateNodeId(str(anonymous)))
        self.assertEqual(authenticated, StateNodeId(str(authenticated)))
        self.assertEqual(unknown, StateNodeId(str(unknown)))

        # Hash equality contract
        self.assertEqual(hash(anonymous), hash(StateNodeId(str(anonymous))))
        self.assertEqual(hash(authenticated), hash(StateNodeId(str(authenticated))))
        self.assertEqual(hash(unknown), hash(StateNodeId(str(unknown))))

        # Set of 3 distinct states must have length 3
        self.assertEqual(len({anonymous, authenticated, unknown}), 3)

    def test_state_node_id_vs_bare_url(self):
        """StateNodeId must NOT compare equal to a bare URL string."""
        bare_url = "/search"
        state_id = StateNodeId("/search::auth=anonymous::fp=abc")
        self.assertNotEqual(state_id, bare_url)
        self.assertNotEqual(bare_url, state_id)

    def test_collection_membership_semantics(self):
        """Collections (set, dict, list) must preserve distinct state boundaries."""
        id_anon = StateNodeId("http://localhost:3001/#/search::auth=anonymous::fp=111")
        id_auth = StateNodeId("http://localhost:3001/#/search::auth=authenticated::fp=222")

        # List membership
        visited_list = [id_anon]
        self.assertIn(id_anon, visited_list)
        self.assertNotIn(id_auth, visited_list)

        # Dict keying
        d = {id_anon: "anon_data"}
        self.assertEqual(d[id_anon], "anon_data")
        self.assertNotIn(id_auth, d)

        # Set containment
        s = {id_anon}
        self.assertIn(id_anon, s)
        self.assertNotIn(id_auth, s)

    def test_string_operations_preserve_type_and_identity(self):
        """String stripping and formatting operations return valid StateNodeId."""
        raw = "  http://localhost:3001/#/basket::auth=anonymous::fp=999  "
        node_id = StateNodeId(raw.strip())
        self.assertIsInstance(node_id, StateNodeId)
        self.assertEqual(str(node_id), "http://localhost:3001/#/basket::auth=anonymous::fp=999")
        self.assertEqual(node_id.strip(), node_id)


class TestAUD02InteractionNodeDictExactMembership(unittest.TestCase):
    """Test AUD-02: InteractionNodeDict exact lookups and ambiguous URL policy."""

    def setUp(self):
        self.dict = InteractionNodeDict()
        self.base_url = "http://localhost:3001/#/profile"
        self.id_anon = format_node_id(self.base_url, "anonymous", "fp1")
        self.id_auth = format_node_id(self.base_url, "authenticated", "fp2")
        self.id_unk = format_node_id(self.base_url, "unknown", "fp3")

        self.node_anon = InteractionNode(id=self.id_anon, url=self.base_url, auth_status="anonymous")
        self.node_auth = InteractionNode(id=self.id_auth, url=self.base_url, auth_status="authenticated")
        self.node_unk = InteractionNode(id=self.id_unk, url=self.base_url, auth_status="unknown")

    def test_exact_state_aware_lookups(self):
        """Exact state-aware keys perform strict dictionary lookup without URL fallback."""
        self.dict[self.id_anon] = self.node_anon
        self.dict[self.id_auth] = self.node_auth
        self.dict[self.id_unk] = self.node_unk

        self.assertEqual(self.dict[self.id_anon], self.node_anon)
        self.assertEqual(self.dict[self.id_auth], self.node_auth)
        self.assertEqual(self.dict[self.id_unk], self.node_unk)

        # Missing state ID raises KeyError on __getitem__ and returns None on .get()
        missing_id = format_node_id(self.base_url, "session_expired", "fp4")
        with self.assertRaises(KeyError):
            _ = self.dict[missing_id]
        self.assertIsNone(self.dict.get(missing_id))
        self.assertNotIn(missing_id, self.dict)

    def test_unambiguous_bare_url_lookup(self):
        """When exactly one state exists for a bare URL, lookup succeeds."""
        self.dict[self.id_anon] = self.node_anon

        self.assertIn(self.base_url, self.dict)
        self.assertEqual(self.dict[self.base_url], self.node_anon)
        self.assertEqual(self.dict.get(self.base_url), self.node_anon)

    def test_ambiguous_bare_url_lookup_raises_error(self):
        """When multiple states exist for a bare URL, bare URL lookup raises AmbiguousNodeLookupError."""
        self.dict[self.id_anon] = self.node_anon
        self.dict[self.id_auth] = self.node_auth

        # Membership check evaluates to False to prevent false assumptions
        self.assertNotIn(self.base_url, self.dict)

        # __getitem__ raises explicit AmbiguousNodeLookupError
        with self.assertRaises(AmbiguousNodeLookupError):
            _ = self.dict[self.base_url]

        # .get() returns default None
        self.assertIsNone(self.dict.get(self.base_url))

        # Explicit lookup methods resolve unambiguously
        self.assertEqual(self.dict.find_node(self.base_url, auth_status="anonymous"), self.node_anon)
        self.assertEqual(self.dict.find_node(self.base_url, auth_status="authenticated"), self.node_auth)
        self.assertEqual(len(self.dict.get_all_for_url(self.base_url)), 2)


class TestAUD02ProductionGraphConstruction(unittest.TestCase):
    """Test AUD-02: Production build_interaction_graph multi-state coexistence."""

    def test_mandatory_multi_state_coexistence(self):
        """Mandatory production scenario: 3 distinct snapshots for the same route coexist."""
        anon_snap = PageSnapshot(url="http://localhost:3001/#/search", title="Search (Anon)", auth_status="anonymous")
        auth_snap = PageSnapshot(url="http://localhost:3001/#/search", title="Search (Auth)", auth_status="authenticated")
        unk_snap = PageSnapshot(url="http://localhost:3001/#/search", title="Search (Spec)", auth_status="unknown")

        graph = build_interaction_graph([anon_snap, auth_snap, unk_snap], [], base_url="http://localhost:3001/#/")

        # Must return InteractionGraph container supporting both attribute access and tuple unpacking
        self.assertIsInstance(graph, InteractionGraph)
        self.assertEqual(len(graph.nodes), 3)
        self.assertEqual(len(graph), 2)
        nodes, edges = graph
        self.assertIs(nodes, graph.nodes)
        self.assertIs(edges, graph.edges)

        # Verify all 3 states are represented
        statuses = {node.auth_status for node in graph.nodes.values()}
        self.assertEqual(statuses, {"anonymous", "authenticated", "unknown"})

    def test_state_aware_edge_construction(self):
        """Transitions originating from anonymous state connect to anonymous/target state."""
        home_anon = PageSnapshot(
            url="http://localhost:3001/#/",
            title="Home",
            auth_status="anonymous",
            interactive_elements=[
                {"tag": "button", "id": "search-btn", "selector": "#search-btn", "href": "http://localhost:3001/#/search"}
            ],
            links=["http://localhost:3001/#/search"],
        )
        tc_anon = TestCase(
            id="TC-ANON-NAV",
            title="Anonymous Navigation",
            page_url="http://localhost:3001/#/",
            status="passed",
            actions=[FunctionalAction(action="navigate", selector="http://localhost:3001/#/search")],
        )
        tc_anon.auth_status = "anonymous"

        graph = build_interaction_graph([home_anon], [tc_anon], base_url="http://localhost:3001/#/")
        self.assertGreaterEqual(len(graph.edges), 1)

        # Verified edge must connect anonymous home to anonymous/untested search
        nav_edge = next(e for e in graph.edges.values() if e.trigger_action == "navigate")
        self.assertIn("auth=anonymous", nav_edge.source)
        self.assertEqual(nav_edge.status, "verified")


class TestAUD02AdaptiveEngineIntegration(unittest.TestCase):
    """Test AUD-02: AdaptiveExecutionEngine candidate pool lookup and dynamic discovery."""

    def test_candidate_pool_element_lookup_with_multiple_states(self):
        """Candidate pool exercised element matching checks all nodes matching tc_url."""
        base_url = "http://localhost:3001/#/"
        nodes = InteractionNodeDict()
        edges: dict[str, InteractionEdge] = {}

        # Add both anonymous and authenticated states at same URL
        id_anon = format_node_id("http://localhost:3001/#/search", "anonymous", "fp1", base_url)
        id_auth = format_node_id("http://localhost:3001/#/search", "authenticated", "fp2", base_url)

        nodes[id_anon] = InteractionNode(
            id=id_anon,
            url="http://localhost:3001/#/search",
            interactive_elements=[{"tag": "button", "id": "btn-anon", "text": "Filter Anon"}],
            auth_status="anonymous",
        )
        nodes[id_auth] = InteractionNode(
            id=id_auth,
            url="http://localhost:3001/#/search",
            interactive_elements=[{"tag": "button", "id": "btn-auth", "text": "Filter Auth"}],
            auth_status="authenticated",
        )

        req = RunRequest(url=base_url)
        from pathlib import Path
        engine = AdaptiveExecutionEngine(req, evidence_dir=Path(tempfile.mkdtemp()))

        # Call _update_interaction_graph with authenticated test case
        tc_auth = TestCase(
            id="TC-AUTH-01",
            title="Authenticated Filter",
            page_url="http://localhost:3001/#/search",
            status="passed",
            actions=[FunctionalAction(action="click", selector="#btn-auth")],
            step_results=[MagicMock(action="click", status="passed", step_number=1, actual_state="Observed")],
        )
        tc_auth.auth_status = "authenticated"
        engine._update_interaction_graph(nodes, edges, tc_auth, base_url)

        # Authenticated node must be visited
        self.assertTrue(nodes[id_auth].visited)

    def test_dynamic_page_discovery_does_not_collapse_states(self):
        """Reconciliation of newly discovered pages in adaptive loop preserves state boundaries."""
        base_url = "http://localhost:3001/#/"
        nodes = InteractionNodeDict()
        id_anon = format_node_id("http://localhost:3001/#/basket", "anonymous", "fp1", base_url)
        nodes[id_anon] = InteractionNode(
            id=id_anon,
            url="http://localhost:3001/#/basket",
            auth_status="anonymous",
            interactive_elements=[],
        )

        # Simulate execution discovering an authenticated snapshot for basket
        auth_snap = PageSnapshot(
            url="http://localhost:3001/#/basket",
            title="Basket (Auth)",
            auth_status="authenticated",
            interactive_elements=[{"tag": "button", "id": "checkout-btn"}],
        )

        fp_auth = compute_state_fingerprint(auth_snap.url, "authenticated", [], base_url=base_url)
        snap_node_id = format_node_id(auth_snap.url, "authenticated", fp_auth, base_url=base_url)

        # Emulate adaptive engine reconciliation logic (lines 933-945)
        if snap_node_id not in nodes:
            nodes[snap_node_id] = InteractionNode(
                id=snap_node_id,
                url=canonical_state_url(auth_snap.url, base_url),
                title=auth_snap.title,
                discovered=True,
                visited=True,
                interactive_elements=list(auth_snap.interactive_elements),
                auth_status="authenticated",
                state_fingerprint=fp_auth,
            )

        # Both states must coexist in nodes!
        self.assertEqual(len(nodes), 2)
        self.assertIn(id_anon, nodes)
        self.assertIn(snap_node_id, nodes)
        self.assertEqual(nodes[snap_node_id].auth_status, "authenticated")


class TestAUD03AuthenticationContradiction(unittest.TestCase):
    """Test AUD-03: Conflict resolution between on-screen error banner and positive storage token."""

    def test_storage_token_with_error_banner_is_conflicting(self):
        """When positive storage token coexists with error banner, classification is conflicting/unknown."""
        mock_page = MagicMock()
        # Mock error banner locator
        error_loc = MagicMock()
        error_loc.first.is_visible.return_value = True
        error_loc.first.text_content.return_value = "Invalid email or password."

        # Mock selector locator (returns invisible)
        other_loc = MagicMock()
        other_loc.first.is_visible.return_value = False

        def locator_side_effect(sel):
            if any(k in sel for k in ("error", "alert", "snack")):
                return error_loc
            return other_loc

        mock_page.locator.side_effect = locator_side_effect
        mock_page.evaluate.return_value = "stale-jwt-token-12345"

        creds = Credentials(
            username="test@example.com",
            password="secret_password_999",
            auth_token_key="token",
        )

        res = classify_authentication_state(mock_page, credentials=creds)

        # Must report conflicting / unknown, NOT authenticated
        self.assertEqual(res.verification_status, "conflicting")
        self.assertEqual(res.auth_status, "unknown")
        self.assertEqual(res.failure_diagnosis, "uncertain_authentication")

        # Password must be redacted from all evidence lines
        for ev in res.evidence:
            self.assertNotIn("secret_password_999", ev)

    def test_error_banner_without_token_is_failed_anonymous(self):
        """When only error banner exists without positive signals, classification is failed/anonymous."""
        mock_page = MagicMock()
        error_loc = MagicMock()
        error_loc.first.is_visible.return_value = True
        error_loc.first.text_content.return_value = "Invalid email or password."

        other_loc = MagicMock()
        other_loc.first.is_visible.return_value = False

        def locator_side_effect(sel):
            if any(k in sel for k in ("error", "alert", "snack")):
                return error_loc
            return other_loc

        mock_page.locator.side_effect = locator_side_effect
        mock_page.evaluate.return_value = None

        creds = Credentials(
            username="test@example.com",
            password="secret_password_999",
            auth_token_key="token",
        )

        res = classify_authentication_state(mock_page, credentials=creds)

        self.assertEqual(res.verification_status, "failed")
        self.assertEqual(res.auth_status, "anonymous")
        self.assertEqual(res.failure_diagnosis, "invalid_credentials")


class TestAUD04SessionExpirationIntentDetection(unittest.TestCase):
    """Test AUD-04: Session expiration intent detection strictly from current_action."""

    def test_logout_in_test_title_does_not_suppress_unexpected_expiration(self):
        """A test titled 'Logout Validation' navigating to profile redirected to login is EXPIRED."""
        mock_page = MagicMock()
        mock_page.url = "http://localhost:3001/#/login"
        mock_page.locator.return_value.first.is_visible.return_value = False
        mock_page.evaluate.return_value = None

        test_case = TestCase(
            id="TC-LOGOUT-VAL",
            title="User Logout Journey and Session Teardown",
            category="logout",
        )
        # Action is navigating to protected profile, NOT clicking logout
        profile_action = FunctionalAction(action="navigate", selector="http://localhost:3001/#/profile")

        is_expired, reason = detect_session_expiration(
            mock_page,
            was_authenticated=True,
            current_action=profile_action,
            test_case=test_case,
        )

        # Must detect expiration despite "logout" in test title!
        self.assertTrue(is_expired)
        self.assertIn("unexpected redirect to login", reason.lower())

    def test_clicking_logout_control_is_intentional(self):
        """Current action clicking logout control is intentional and NOT session expiration."""
        mock_page = MagicMock()
        mock_page.url = "http://localhost:3001/#/login"

        logout_action = FunctionalAction(action="click", selector="#logoutButton", description="Click log out")

        is_expired, reason = detect_session_expiration(
            mock_page,
            was_authenticated=True,
            current_action=logout_action,
        )

        self.assertFalse(is_expired)
        self.assertIn("Intentional logout action", reason)

    def test_navigating_to_login_is_intentional(self):
        """Current action navigating explicitly to login is intentional."""
        mock_page = MagicMock()
        mock_page.url = "http://localhost:3001/#/login"

        nav_login_action = FunctionalAction(action="navigate", selector="http://localhost:3001/#/login")

        is_expired, reason = detect_session_expiration(
            mock_page,
            was_authenticated=True,
            current_action=nav_login_action,
        )

        self.assertFalse(is_expired)
        self.assertIn("Intentional navigation to login", reason)


class TestTechnicalDebtRemediations(unittest.TestCase):
    """Test Technical Debt items: SQLite persistence, ApplicationState, and Playwright sync/async."""

    def test_sqlite_persistence_failure_is_observable(self):
        """Persistence failures raise DatabaseQueryError instead of silently returning success."""
        # Using an invalid / read-only SQLite path that fails write
        invalid_db_url = "sqlite:///invalid_path_does_not_exist/test.db"
        res = RunResult(
            run_id="run_fail_persist",
            request=RunRequest(url="http://localhost:3001"),
            pages=[],
            findings=[],
            test_cases=[],
            status="passed",
        )

        with self.assertRaises(DatabaseQueryError):
            save_run(res, db_url=invalid_db_url)

    def test_sqlite_coverage_report_dataclass_serializes_cleanly(self):
        """CoverageReport dataclass passed to save_run is serialized without TypeError."""
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
            db_path = tf.name

        try:
            db_url = f"sqlite:///{db_path}"
            cov_report = CoverageReport(
                discovered_pages=5,
                visited_pages=3,
                page_coverage_pct=60.0,
                observed_interactive_elements=10,
                exercised_interactive_elements=4,
                element_coverage_pct=40.0,
            )
            res = RunResult(
                run_id="run_dataclass_cov",
                request=RunRequest(url="http://localhost:3001"),
                pages=[],
                findings=[],
                test_cases=[],
                status="passed",
                coverage=cov_report,
            )

            # Must succeed without throwing TypeError: Object of type CoverageReport is not JSON serializable
            save_run(res, db_url=db_url)
        finally:
            if os.path.exists(db_path):
                os.remove(db_path)

    def test_sync_extract_dom_context_flags_with_async_page_mock(self):
        """Passing an async Page mock to synchronous extractor does not raise coroutine warning."""
        async_mock_page = MagicMock()
        # Make evaluate a coroutine function
        async def mock_eval(script):
            return ["dialog_open", "banner_present"]
        async_mock_page.evaluate = mock_eval
        async_mock_page.context_flags = ["dialog_open"]

        # Call synchronous extractor
        flags = extract_dom_context_flags(async_mock_page)
        self.assertIsInstance(flags, list)
        self.assertIn("dialog_open", flags)

    def test_async_extract_dom_context_flags_awaits_async_page(self):
        """async_extract_dom_context_flags awaits coroutine and returns flags."""
        async_mock_page = MagicMock()
        async def mock_eval(script):
            return ["dialog_open", "cart_non_empty"]
        async_mock_page.evaluate = mock_eval

        flags = asyncio.run(async_extract_dom_context_flags(async_mock_page))
        self.assertEqual(flags, ["cart_non_empty", "dialog_open"])

    def test_application_state_deferred_abstraction(self):
        """ApplicationState constructs cleanly with computed deterministic fingerprint."""
        app_state = evaluate_application_state(
            url="http://localhost:3001/#/basket",
            auth_status="authenticated",
            context_flags=["cart_non_empty"],
            evidence=["token present"],
            confidence=0.9,
            verification_status="verified",
        )
        self.assertIsInstance(app_state, ApplicationState)
        self.assertEqual(app_state.auth_status, "authenticated")
        self.assertTrue(len(app_state.state_fingerprint) >= 8)
        self.assertEqual(app_state.context_flags, ["cart_non_empty"])


if __name__ == "__main__":
    unittest.main()
