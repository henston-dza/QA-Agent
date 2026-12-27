import unittest
from unittest.mock import MagicMock, patch
from pathlib import Path

from qa_agent.core.models import (
    Credentials,
    PageSnapshot,
    RoleAccount,
    RunRequest,
)
from qa_agent.logic.planner import create_test_plan
from qa_agent.testing.authorization import (
    run_authorization_tests,
    _is_denial_response,
    _is_privileged_route,
)


class TestAuthorization(unittest.TestCase):
    def setUp(self):
        self.evidence_dir = Path("/tmp/evidence")
        
        self.admin_role = RoleAccount(
            role="Admin",
            credentials=Credentials(username="admin", password="password"),
            api_headers={"Authorization": "Bearer admin-token"}
        )
        self.customer_role = RoleAccount(
            role="Customer",
            credentials=Credentials(username="customer", password="password"),
            api_headers={"Authorization": "Bearer customer-token"}
        )
        
        self.request = RunRequest(
            url="https://example.com",
            security_authorized=True,
            role_accounts=[self.admin_role, self.customer_role]
        )

    def test_planner_generation(self):
        """Test planner generation."""
        plan = create_test_plan(self.request)
        ids = {tc.id for tc in plan}
        
        # Verify planner added AUTHZ cases
        self.assertIn("AUTHZ-001", ids)
        self.assertIn("AUTHZ-002", ids)
        self.assertIn("AUTHZ-003", ids)
        self.assertIn("AUTHZ-004", ids)

    def test_planner_generation_without_roles(self):
        req = RunRequest(url="https://example.com", security_authorized=True, role_accounts=[])
        plan = create_test_plan(req)
        ids = {tc.id for tc in plan}
        self.assertNotIn("AUTHZ-001", ids)

    def test_is_denial_response(self):
        self.assertTrue(_is_denial_response(401, "", "https://example.com/admin", "https://example.com/admin"))
        self.assertTrue(_is_denial_response(403, "", "https://example.com/admin", "https://example.com/admin"))
        self.assertTrue(_is_denial_response(200, "Access Denied!", "https://example.com/admin", "https://example.com/admin"))
        self.assertTrue(_is_denial_response(200, "<html><body>Login to continue</body></html>", "https://example.com/login", "https://example.com/admin"))
        self.assertFalse(_is_denial_response(200, "Welcome Admin", "https://example.com/admin", "https://example.com/admin"))

    def test_is_privileged_route(self):
        self.assertTrue(_is_privileged_route("https://example.com/admin/dashboard"))
        self.assertTrue(_is_privileged_route("https://example.com/users/settings"))
        self.assertFalse(_is_privileged_route("https://example.com/home"))
        self.assertFalse(_is_privileged_route("https://example.com/products/123"))

    @patch("qa_agent.testing.authorization._test_api_authorization")
    @patch("playwright.sync_api.sync_playwright")
    def test_admin_access(self, mock_playwright, mock_api_auth):
        """Test that admin access works correctly without generating a vulnerability finding."""
        mock_api_auth.return_value = []
        mock_pw = MagicMock()
        mock_playwright.return_value.__enter__.return_value = mock_pw
        mock_page = mock_pw.chromium.launch().new_context().new_page()
        
        def mock_evaluate(script):
            if "navLinks" in script:
                return {"links": ["https://example.com/admin", "https://example.com/home"], "navLinks": []}
            return []
        
        mock_page.evaluate.side_effect = mock_evaluate
        mock_page.locator.return_value.first.is_visible.return_value = False
        mock_page.content.return_value = "Welcome Admin!"
        
        findings = run_authorization_tests(self.request, [], self.evidence_dir)
        
        # Should only have AUTHZ-001 (Summary), no vulnerability finding for admin
        authz_summary = next((f for f in findings if f.id == "AUTHZ-001"), None)
        self.assertIsNotNone(authz_summary)
        
        # There should be no AUTHZ-002 findings because no lower-privileged role accessed it
        authz_direct = next((f for f in findings if "AUTHZ-002" in f.id), None)
        self.assertIsNone(authz_direct)

    @patch("qa_agent.testing.authorization._test_api_authorization")
    @patch("playwright.sync_api.sync_playwright")
    def test_customer_access(self, mock_playwright, mock_api_auth):
        """Test customer access to standard routes."""
        mock_api_auth.return_value = []
        mock_pw = MagicMock()
        mock_playwright.return_value.__enter__.return_value = mock_pw
        mock_page = mock_pw.chromium.launch().new_context().new_page()
        
        # Simulate Customer only seeing home and settings (where settings might be privileged, but let's just make it home)
        def mock_evaluate(script):
            if "navLinks" in script:
                return {"links": ["https://example.com/home"], "navLinks": []}
            return []
            
        mock_page.evaluate.side_effect = mock_evaluate
        mock_page.locator.return_value.first.is_visible.return_value = False
        
        findings = run_authorization_tests(self.request, [], self.evidence_dir)
        
        # Only summary finding
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].id, "AUTHZ-001")

    @patch("qa_agent.testing.authorization._test_api_authorization")
    @patch("playwright.sync_api.sync_playwright")
    def test_customer_blocked_from_admin_route(self, mock_playwright, mock_api_auth):
        """Test that customer being blocked from admin route is handled correctly (no finding)."""
        mock_api_auth.return_value = []
        mock_pw = MagicMock()
        mock_playwright.return_value.__enter__.return_value = mock_pw
        mock_page = mock_pw.chromium.launch().new_context().new_page()
        
        eval_responses = [
            {"links": ["https://example.com/admin", "https://example.com/home"]}, # Admin discover
            {"links": ["https://example.com/home"]}, # Customer discover
            [] 
        ]
        mock_page.evaluate.side_effect = lambda script: eval_responses.pop(0) if eval_responses else []
        mock_page.locator.return_value.first.is_visible.return_value = False
        
        # Customer tries to access /admin and gets 403 Forbidden!
        mock_page.content.return_value = "403 Forbidden"
        mock_page.url = "https://example.com/admin"
        
        findings = run_authorization_tests(self.request, [], self.evidence_dir)
        
        # Should have AUTHZ-001 summary
        authz_summary = next((f for f in findings if f.id == "AUTHZ-001"), None)
        self.assertIsNotNone(authz_summary)
        
        # Customer was blocked (which is good), so NO AUTHZ-002 finding should be generated!
        authz_direct = next((f for f in findings if "AUTHZ-002" in f.id), None)
        self.assertIsNone(authz_direct)

    @patch("qa_agent.testing.authorization._test_api_authorization")
    @patch("playwright.sync_api.sync_playwright")
    def test_finding_generation(self, mock_playwright, mock_api_auth):
        """Test that a finding is generated when access is improperly granted."""
        mock_api_auth.return_value = []
        mock_pw = MagicMock()
        mock_playwright.return_value.__enter__.return_value = mock_pw
        mock_page = mock_pw.chromium.launch().new_context().new_page()
        
        eval_responses = [
            {"links": ["https://example.com/admin", "https://example.com/home"]}, # Admin discover
            {"links": ["https://example.com/home"]}, # Customer discover
            [] 
        ]
        mock_page.evaluate.side_effect = lambda script: eval_responses.pop(0) if eval_responses else []
        mock_page.locator.return_value.first.is_visible.return_value = False
        
        # Mock page content for Phase 3 (Customer accessing /admin but gets Welcome!)
        mock_page.content.return_value = "Welcome to the secret admin page!"
        mock_page.url = "https://example.com/admin"
        
        findings = run_authorization_tests(self.request, [], self.evidence_dir)
        
        authz_direct = next((f for f in findings if "AUTHZ-002" in f.id), None)
        self.assertIsNotNone(authz_direct)
        self.assertIn("Customer", authz_direct.title)
        self.assertIn("https://example.com/admin", authz_direct.actual)

    @patch("qa_agent.testing.authorization.urlopen")
    def test_api_authorization(self, mock_urlopen):
        """Test API authorization."""
        snapshots = [PageSnapshot(
            url="https://example.com", title="", status=200, links=[], forms=0, buttons=0,
            inputs=[], images=[], headings=[], has_main_landmark=True, language="en",
            api_urls=["https://example.com/api/admin/data"]
        )]
        
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = b'{"secret": "data"}'
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp
        
        from qa_agent.testing.authorization import _test_api_authorization
        api_findings = _test_api_authorization(self.request, snapshots)
        
        ids = [f.id for f in api_findings]
        
        self.assertTrue(any("UNAUTH" in i for i in ids))
        self.assertTrue(any("INVALID" in i for i in ids))
        self.assertTrue(any("CROSS" in i for i in ids))

if __name__ == "__main__":
    unittest.main()
