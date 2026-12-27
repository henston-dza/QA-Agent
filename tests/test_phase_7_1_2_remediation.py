"""Tests for Phase 7.1.2: State Identity and Authentication Remediation.

Covers:
1. Part A (F-01): State-aware node identity and dictionary coexistence without collapsing.
2. Part B (F-03): Default auth_status is 'unknown' across dataclass, from_dict(), and speculative link targets.
3. Part C (F-04): Independent multi-signal authentication classification, contradiction detection, and secret redaction.
4. Part D (F-05): Session expiration vs intentional logout/login navigation exemption.
5. Part E (F-02): Evidence-based DOM context flag extraction and deterministic state fingerprinting.
6. Part F (F-06): Generic auth selector filtering expansion (span, section, form, mat-sidenav).
"""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from qa_agent.core.models import (
    Credentials,
    FunctionalAction,
    InteractionEdge,
    InteractionNode,
    PageSnapshot,
    TestCase,
)
from qa_agent.logic.coverage import (
    build_interaction_graph,
    calculate_coverage_metrics,
)
from qa_agent.logic.state_intelligence import (
    AuthClassification,
    InteractionNodeDict,
    canonical_state_url,
    classify_authentication_state,
    compute_state_fingerprint,
    detect_session_expiration,
    extract_dom_context_flags,
    extract_node_url,
    format_node_id,
    is_generic_auth_selector,
    is_legacy_node_id,
)


class TestPhase712PartAStateAwareNodeIdentity(unittest.TestCase):
    """Test state-aware node identity and InteractionNodeDict coexistence."""

    def test_anonymous_and_authenticated_nodes_coexist_at_same_url(self):
        nodes = InteractionNodeDict()
        base_url = "http://localhost:3000/#/basket"
        
        fp_anon = compute_state_fingerprint(base_url, "anonymous")
        id_anon = format_node_id(base_url, "anonymous", fp_anon)
        node_anon = InteractionNode(
            id=id_anon,
            url=base_url,
            title="Basket (Anonymous)",
            auth_status="anonymous",
            state_fingerprint=fp_anon,
        )

        fp_auth = compute_state_fingerprint(base_url, "authenticated")
        id_auth = format_node_id(base_url, "authenticated", fp_auth)
        node_auth = InteractionNode(
            id=id_auth,
            url=base_url,
            title="Basket (Authenticated)",
            auth_status="authenticated",
            state_fingerprint=fp_auth,
        )

        nodes[id_anon] = node_anon
        nodes[id_auth] = node_auth

        # Both states must coexist in the interaction dictionary
        self.assertEqual(len(nodes), 2)
        self.assertIn(id_anon, nodes)
        self.assertIn(id_auth, nodes)
        self.assertEqual(nodes[id_anon].auth_status, "anonymous")
        self.assertEqual(nodes[id_auth].auth_status, "authenticated")

        # Bare URL lookup is ambiguous because 2 distinct states match
        self.assertNotIn(base_url, nodes)
        from qa_agent.logic.state_intelligence import AmbiguousNodeLookupError
        with self.assertRaises(AmbiguousNodeLookupError):
            _ = nodes[base_url]
        self.assertIsNone(nodes.get(base_url))

        # Explicit find_node or get_all_for_url resolves unambiguously
        anon_found = nodes.find_node(base_url, auth_status="anonymous")
        self.assertIsNotNone(anon_found)
        self.assertEqual(anon_found.auth_status, "anonymous")

        auth_found = nodes.find_node(base_url, auth_status="authenticated")
        self.assertIsNotNone(auth_found)
        self.assertEqual(auth_found.auth_status, "authenticated")

        all_basket = nodes.get_all_for_url(base_url)
        self.assertEqual(len(all_basket), 2)

    def test_unknown_and_anonymous_nodes_coexist(self):
        nodes = InteractionNodeDict()
        base_url = "http://localhost:3000/#/profile"
        
        id_unk = format_node_id(base_url, "unknown")
        node_unk = InteractionNode(id=id_unk, url=base_url, auth_status="unknown")
        
        id_anon = format_node_id(base_url, "anonymous")
        node_anon = InteractionNode(id=id_anon, url=base_url, auth_status="anonymous")

        nodes[id_unk] = node_unk
        nodes[id_anon] = node_anon

        self.assertEqual(len(nodes), 2)
        self.assertIn(id_unk, nodes)
        self.assertIn(id_anon, nodes)

    def test_same_url_and_same_state_merges_without_duplication(self):
        nodes = InteractionNodeDict()
        url = "http://localhost:3000/#/search"
        fp = compute_state_fingerprint(url, "anonymous")
        node_id = format_node_id(url, "anonymous", fp)

        node1 = InteractionNode(id=node_id, url=url, auth_status="anonymous", state_fingerprint=fp)
        nodes[node_id] = node1
        self.assertEqual(len(nodes), 1)

        # Re-adding identical state must not create duplicates
        nodes[node_id] = node1
        self.assertEqual(len(nodes), 1)

    def test_graph_edges_connect_to_state_specific_nodes(self):
        pages = [
            PageSnapshot(url="http://localhost:3000/", title="Home", status=200, links=["http://localhost:3000/#/basket"]),
        ]
        test_cases = [
            TestCase(
                id="TC-NAV",
                title="Navigate to Basket",
                page_url="http://localhost:3000/",
                actions=[FunctionalAction(action="navigate", selector="http://localhost:3000/#/basket")],
                status="passed",
            )
        ]
        nodes, edges = build_interaction_graph(pages, test_cases, base_url="http://localhost:3000/")
        
        # Edge source and target must use state-aware IDs
        edge = next(iter(edges.values()))
        self.assertIn("::auth=", edge.source)
        self.assertIn("::auth=", edge.target)
        self.assertEqual(extract_node_url(edge.source), "http://localhost:3000/")
        self.assertEqual(extract_node_url(edge.target), "http://localhost:3000/#/basket")

    def test_legacy_bare_url_lookup_and_deserialization(self):
        nodes = InteractionNodeDict()
        # Legacy node with bare URL as ID
        legacy_node = InteractionNode.from_dict({
            "id": "http://localhost:3000/#/contact",
            "url": "http://localhost:3000/#/contact",
            "title": "Contact",
        })
        nodes[legacy_node.id] = legacy_node

        self.assertTrue(is_legacy_node_id(legacy_node.id))
        self.assertEqual(extract_node_url(legacy_node.id), "http://localhost:3000/#/contact")
        self.assertIn("http://localhost:3000/#/contact", nodes)
        self.assertEqual(nodes["http://localhost:3000/#/contact"].title, "Contact")

    def test_page_coverage_denominator_stability_with_multiple_states(self):
        nodes = InteractionNodeDict()
        basket_url = "http://localhost:3000/#/basket"
        
        # 2 distinct states for the SAME route
        id1 = format_node_id(basket_url, "anonymous", "fp111111")
        id2 = format_node_id(basket_url, "authenticated", "fp222222")
        nodes[id1] = InteractionNode(id=id1, url=basket_url, auth_status="anonymous", visited=True)
        nodes[id2] = InteractionNode(id=id2, url=basket_url, auth_status="authenticated", visited=True)

        metrics = calculate_coverage_metrics(nodes, {}, [])
        # Both states represent the SAME route; discovered_pages must be 1, NOT 2!
        self.assertEqual(metrics["discovered_pages"], 1)
        self.assertEqual(metrics["visited_pages"], 1)
        self.assertEqual(metrics["page_coverage_pct"], 100.0)


class TestPhase712PartBInteractionNodeDefaults(unittest.TestCase):
    """Test default auth_status is 'unknown' across dataclass, from_dict, and discovery."""

    def test_interaction_node_dataclass_default_is_unknown(self):
        node = InteractionNode(id="test-1", url="http://localhost:3000/#/items")
        self.assertEqual(node.auth_status, "unknown")

    def test_interaction_node_from_dict_without_auth_status_defaults_to_unknown(self):
        data = {"id": "test-2", "url": "http://localhost:3000/#/about"}
        node = InteractionNode.from_dict(data)
        self.assertEqual(node.auth_status, "unknown")

    def test_interaction_node_from_dict_with_none_or_empty_defaults_to_unknown(self):
        node1 = InteractionNode.from_dict({"id": "t1", "url": "u", "auth_status": None})
        node2 = InteractionNode.from_dict({"id": "t2", "url": "u", "auth_status": ""})
        self.assertEqual(node1.auth_status, "unknown")
        self.assertEqual(node2.auth_status, "unknown")

    def test_link_discovered_speculative_node_has_unknown_auth_status(self):
        pages = [
            PageSnapshot(url="http://localhost:3000/", title="Home", status=200, links=["http://localhost:3000/#/speculative"]),
        ]
        nodes, edges = build_interaction_graph(pages, [], base_url="http://localhost:3000/")
        speculative_node = nodes.get("http://localhost:3000/#/speculative")
        self.assertIsNotNone(speculative_node)
        self.assertEqual(speculative_node.auth_status, "unknown")


class TestPhase712PartCMultiSignalAuthClassification(unittest.TestCase):
    """Test independent multi-signal evaluation and contradiction detection."""

    def test_independent_signal_evaluation_contradiction_detects_conflicting(self):
        creds = Credentials(
            username="test@example.com",
            password="SecretPassword123!",
            authenticated_selector="button#logout",
            authenticated_url="http://localhost:3000/#/profile",
        )
        mock_page = MagicMock()
        # Selector is visible (passes), but current route is /login (fails authenticated_url check)
        loc = MagicMock()
        loc.first.is_visible.return_value = True
        mock_page.locator.return_value = loc

        res = classify_authentication_state(
            mock_page,
            current_url="http://localhost:3000/#/login",
            credentials=creds,
        )

        # Must unpack cleanly as a 4-tuple
        status, evidence, conf, diag = res
        self.assertEqual(status, "unknown")
        self.assertEqual(diag, "uncertain_authentication")
        self.assertEqual(res.verification_status, "conflicting")
        self.assertTrue(any("Authenticated selector 'button#logout' is visible" in e for e in evidence))
        self.assertTrue(any("Route did not match" in e for e in evidence))

    def test_all_signals_agree_returns_authenticated(self):
        creds = Credentials(
            username="test@example.com",
            password="SecretPassword123!",
            authenticated_selector="button#logout",
            authenticated_url="http://localhost:3000/#/profile",
        )
        mock_page = MagicMock()
        loc = MagicMock()
        loc.first.is_visible.return_value = True
        mock_page.locator.return_value = loc

        res = classify_authentication_state(
            mock_page,
            current_url="http://localhost:3000/#/profile",
            credentials=creds,
        )
        self.assertEqual(res.auth_status, "authenticated")
        self.assertEqual(res.verification_status, "verified")
        self.assertGreaterEqual(res.confidence, 0.90)

    def test_secret_redaction_in_classification_evidence(self):
        creds = Credentials(
            username="admin@test.com",
            password="SuperSecretPassword999",
            authenticated_selector="SuperSecretPassword999_selector",
        )
        mock_page = MagicMock()
        mock_page.locator.side_effect = Exception("Failed finding SuperSecretPassword999_selector")

        res = classify_authentication_state(mock_page, credentials=creds)
        for ev in res.evidence:
            self.assertNotIn("SuperSecretPassword999", ev)
            self.assertIn("[REDACTED]", ev)


class TestPhase712PartDSessionExpirationVsIntentionalNavigation(unittest.TestCase):
    """Test intentional logout/login navigation is exempted from session expiration."""

    def test_intentional_logout_test_case_is_not_expired(self):
        mock_page = MagicMock()
        mock_page.url = "http://localhost:3000/#/login"
        logout_tc = TestCase(
            id="TC-LOGOUT-01",
            title="User Logout Journey",
            category="logout",
        )
        logout_action = FunctionalAction(action="click", selector="#logout", description="User clicks logout")
        is_expired, reason = detect_session_expiration(
            mock_page,
            was_authenticated=True,
            current_action=logout_action,
            test_case=logout_tc,
        )
        self.assertFalse(is_expired)
        self.assertIn("Intentional logout", reason)

    def test_intentional_logout_click_action_is_not_expired(self):
        mock_page = MagicMock()
        mock_page.url = "http://localhost:3000/#/login"
        logout_action = FunctionalAction(
            action="click",
            selector="button#logout",
            description="Click logout button",
        )
        is_expired, reason = detect_session_expiration(
            mock_page,
            was_authenticated=True,
            current_action=logout_action,
        )
        self.assertFalse(is_expired)
        self.assertIn("Intentional logout", reason)

    def test_intentional_login_navigate_action_is_not_expired(self):
        mock_page = MagicMock()
        mock_page.url = "http://localhost:3000/#/login"
        nav_action = FunctionalAction(
            action="navigate",
            selector="http://localhost:3000/#/login",
            description="Navigate to login",
        )
        is_expired, reason = detect_session_expiration(
            mock_page,
            was_authenticated=True,
            current_action=nav_action,
        )
        self.assertFalse(is_expired)
        self.assertIn("Intentional navigation to login", reason)

    def test_unexpected_login_redirect_is_flagged_as_session_expired(self):
        mock_page = MagicMock()
        mock_page.url = "http://localhost:3000/#/login"
        normal_action = FunctionalAction(
            action="click",
            selector="button#checkout",
            description="Proceed to payment",
        )
        is_expired, reason = detect_session_expiration(
            mock_page,
            was_authenticated=True,
            current_action=normal_action,
        )
        self.assertTrue(is_expired)
        self.assertIn("unexpected redirect to login", reason)


class TestPhase712PartEDOMContextFlags(unittest.TestCase):
    """Test minimal evidence-based DOM context flag extraction and state fingerprinting."""

    def test_extract_context_flags_from_html_string(self):
        html = """
        <div class="modal show">
            <mat-dialog-container role="dialog">
                <h2>Welcome Dialog</h2>
            </mat-dialog-container>
        </div>
        <div class="cc-window cookie-banner">We use cookies</div>
        <input type="search" id="searchQuery" value="juice" />
        <span class="warn-notification cart-counter">3</span>
        """
        flags = extract_dom_context_flags(html)
        self.assertIn("dialog_open", flags)
        self.assertIn("banner_present", flags)
        self.assertIn("search_active", flags)
        self.assertIn("cart_non_empty", flags)

    def test_extract_context_flags_from_dict(self):
        dom_dict = {
            "contextFlags": ["dialog_open", "cart_non_empty"],
            "interactiveElements": [],
        }
        flags = extract_dom_context_flags(dom_dict)
        self.assertEqual(flags, ["cart_non_empty", "dialog_open"])

    def test_fingerprint_invariance_to_dynamic_prices_and_timestamps(self):
        url = "http://localhost:3000/#/search"
        fp1 = compute_state_fingerprint(url, "anonymous", context_flags=["cart_non_empty", "$14.99", "2026-11-05"])
        fp2 = compute_state_fingerprint(url, "anonymous", context_flags=["cart_non_empty", "$99.99", "2026-12-31"])
        # Dynamic prices and timestamps must be stripped, yielding identical state fingerprints
        self.assertEqual(fp1, fp2)


class TestPhase712PartFGenericSelectorHardening(unittest.TestCase):
    """Test expanded generic authentication selector filtering."""

    def test_generic_selectors_rejected(self):
        generic_cases = [
            "span", "section", "article", "aside", "form",
            "mat-sidenav", "mat-sidenav-container", "mat-sidenav-content",
            "div", "body", "html", "nav", "header", "footer", "main",
            "div > span", "section span", "mat-sidenav > div",
        ]
        for sel in generic_cases:
            self.assertTrue(is_generic_auth_selector(sel), f"Expected '{sel}' to be classified as generic.")

    def test_specific_selectors_accepted(self):
        specific_cases = [
            "button#logout",
            "#user-profile",
            "[aria-label='User Profile']",
            "button.mat-menu-trigger",
            ".user-avatar",
            "a[href='#/profile']",
        ]
        for sel in specific_cases:
            self.assertFalse(is_generic_auth_selector(sel), f"Expected '{sel}' to NOT be classified as generic.")


if __name__ == "__main__":
    unittest.main()

