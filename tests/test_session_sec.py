import unittest
from unittest.mock import MagicMock, patch
from pathlib import Path
from urllib.error import HTTPError

from qa_agent.core.models import (
    Credentials,
    PageSnapshot,
    RoleAccount,
    RunRequest,
)
from qa_agent.testing.audits import security_header_findings, check_rate_limiting, check_csrf_protection
from qa_agent.testing.functional import _test_session_timeout, _test_logout

class TestSessionAndSecurity(unittest.TestCase):
    def setUp(self):
        self.evidence_dir = Path("/tmp/evidence")

    def test_cookie_security_missing_flags(self):
        """Test SESSION-001 for cookie security."""
        headers = {"set-cookie": "session=123;"} # missing Secure and HttpOnly
        findings = security_header_findings(headers, "https://example.test")
        ids = {f.id for f in findings}
        self.assertIn("SESSION-001", ids)

    def test_cookie_security_with_flags(self):
        headers = {"set-cookie": "session=123; Secure; HttpOnly"}
        findings = security_header_findings(headers, "https://example.test")
        ids = {f.id for f in findings}
        self.assertNotIn("SESSION-001", ids)

    def test_logout_invalidation(self):
        """Test SESSION-002 for logout invalidation."""
        req = RunRequest(url="https://example.test")
        mock_page = MagicMock()
        mock_page.url = "https://example.test/protected"
        mock_page.content.return_value = "Welcome"
        
        # Simulate logout button found
        mock_loc = MagicMock()
        mock_loc.count.return_value = 1
        mock_loc.is_visible.return_value = True
        
        def mock_click(*args, **kwargs):
            mock_page.url = "https://example.test/login"
            mock_page.content.return_value = "login page"

        mock_loc.click.side_effect = mock_click
        mock_page.locator.return_value.first = mock_loc

        # When _test_logout tries to go back to the protected URL
        def mock_goto(url, **kwargs):
            mock_page.url = url
            # Return welcome instead of login, simulating a successful bypass
            mock_page.content.return_value = "Welcome to protected"
            
        mock_page.goto.side_effect = mock_goto

        findings = _test_logout(mock_page, req, self.evidence_dir, Exception)
        ids = {f.id for f in findings}
        self.assertIn("SESSION-002", ids)

    def test_session_timeout(self):
        """Test SESSION-003 and SESSION-004 for session timeout."""
        req = RunRequest(url="https://example.test", session_idle_seconds=1)
        mock_page = MagicMock()
        mock_page.url = "https://example.test"
        mock_page.content.return_value = "Welcome to the protected resource"

        findings = _test_session_timeout(mock_page, req, self.evidence_dir)
        ids = {f.id for f in findings}
        self.assertIn("SESSION-003", ids)
        self.assertIn("SESSION-004", ids)

    @patch('qa_agent.testing.audits.urlopen')
    def test_rate_limit_behavior(self, mock_urlopen):
        """Test SEC-001 authentication rate limiting behavior."""
        req = RunRequest(url="https://example.test", security_authorized=True, allow_active_security_probes=True)
        # Mock urlopen to not raise anything (simulating no 429)
        mock_urlopen.return_value = MagicMock()
        
        findings = check_rate_limiting(req, [])
        ids = {f.id for f in findings}
        self.assertIn("SEC-001", ids)

    @patch('qa_agent.testing.audits.urlopen')
    def test_rate_limit_safety_gating(self, mock_urlopen):
        """Test SEC-001 safety gating: no active probes."""
        req = RunRequest(url="https://example.test", security_authorized=True, allow_active_security_probes=False)
        findings = check_rate_limiting(req, [])
        self.assertEqual(len(findings), 0)
        mock_urlopen.assert_not_called()

    @patch('qa_agent.testing.audits.urlopen')
    def test_csrf_behavior(self, mock_urlopen):
        """Test SEC-002 active CSRF mutation."""
        req = RunRequest(url="https://example.test", security_authorized=True, allow_active_security_probes=True)
        snap = PageSnapshot("https://example.test", "Test", 200, [], 1, 0, [], [], [], False, "en")
        snap.forms_detail = [{"action": "/post", "method": "post", "has_csrf_token": True, "input_count": 2}]
        
        # Simulate server accepting request without CSRF token (returns 200, no exception)
        findings = check_csrf_protection(req, [snap])
        ids = {f.id for f in findings}
        self.assertIn("SEC-002", ids)

    @patch('qa_agent.testing.audits.urlopen')
    def test_csrf_safety_gating(self, mock_urlopen):
        """Test SEC-002 active CSRF mutation safety gating: no active probes."""
        req = RunRequest(url="https://example.test", security_authorized=True, allow_active_security_probes=False)
        snap = PageSnapshot("https://example.test", "Test", 200, [], 1, 0, [], [], [], False, "en")
        snap.forms_detail = [{"action": "/post", "method": "post", "has_csrf_token": True, "input_count": 2}]
        
        findings = check_csrf_protection(req, [snap])
        self.assertEqual(len(findings), 0)
        mock_urlopen.assert_not_called()

if __name__ == '__main__':
    unittest.main()
