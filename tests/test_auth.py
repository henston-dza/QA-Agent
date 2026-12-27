import os
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from qa_agent.core.models import RunRequest, PageSnapshot, Credentials
from qa_agent.logic.planner import create_test_plan
from qa_agent.testing.functional import _test_authentication, _test_logout

class AuthTests(unittest.TestCase):
    def test_planner_generates_auth_tests_when_enabled(self):
        req = RunRequest(url="https://example.test", credentials=Credentials(username="u", password="p"))
        cases = create_test_plan(req)
        ids = {case.id for case in cases}
        self.assertIn("AUTH-001", ids)
        self.assertIn("AUTH-002", ids)
        self.assertIn("SESSION-002", ids)

    def test_planner_skips_auth_tests_when_disabled(self):
        req = RunRequest(url="https://example.test")
        cases = create_test_plan(req)
        ids = {case.id for case in cases}
        self.assertNotIn("AUTH-001", ids)

    def test_invalid_login_tests(self):
        page = MagicMock()
        page.content.return_value = "invalid password"
        req = RunRequest(url="https://example.test", credentials=Credentials(username="u", password="p"))
        
        findings = _test_authentication(page, req, Path("/tmp"))
        
        # Valid login is checked last. If it's expected to fail but doesn't, it generates a finding.
        # Since 'invalid' is in content_lower, has_error is True.
        # For expected_fail=True, has_error=True means it handled the error properly -> NO finding!
        self.assertEqual(len(findings), 0)

    def test_invalid_login_bypassed(self):
        page = MagicMock()
        page.content.return_value = "dashboard"
        page.url = "https://example.test/dashboard"
        page.locator().first.is_visible.side_effect = Exception() # not visible
        
        req = RunRequest(url="https://example.test", credentials=Credentials(username="u", password="p"))
        findings = _test_authentication(page, req, Path("/tmp"))
        
        # Expected to fail, but it logged in (no error, password field hidden, url changed)
        # So we expect findings.
        self.assertGreater(len(findings), 0)
        self.assertTrue(any("invalid-username" in f.title.lower() or "invalid-username" in str(f.steps_to_reproduce) for f in findings))
        self.assertTrue(any("empty-password" in f.title.lower() or "empty-password" in str(f.steps_to_reproduce) for f in findings))

    def test_logout_invalidation(self):
        page = MagicMock()
        page.url = "https://example.test"
        # Content does NOT have login, so it thinks it's still logged in
        page.content.return_value = "dashboard"
        
        req = RunRequest(url="https://example.test", credentials=Credentials(username="u", password="p"))
        findings = _test_logout(page, req, Path("/tmp"), Exception)
        
        self.assertGreater(len(findings), 0)
        # Session not terminated
        self.assertTrue(any("FUNC-LOGOUT-002" in f.id or "AUTH-006" in f.id for f in findings))

if __name__ == "__main__":
    unittest.main()
