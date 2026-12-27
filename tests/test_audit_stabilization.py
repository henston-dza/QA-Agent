import unittest
from qa_agent.core.models import Evidence, Finding, PageSnapshot, RunRequest, RunResult, Severity
from qa_agent.logic.safety import canonical_url, same_origin
from qa_agent.testing.audits import (
    _finding,
    audit_pages,
    check_https_transport,
    compute_accessibility_score,
    security_header_findings,
)
from qa_agent.testing.api import (
    discover_api_urls,
    is_expected_public_endpoint,
    is_protected_endpoint,
)


class TestAuditStabilization(unittest.TestCase):
    def test_finding_id_distinct_across_different_pages(self):
        """Distinct pages with the exact same issue must generate distinct finding IDs."""
        steps_p1 = ["Open http://example.test/page1"]
        steps_p2 = ["Open http://example.test/page2"]
        f1 = _finding(
            "Form inputs lack a programmatic label",
            Severity.HIGH,
            "accessibility",
            steps_p1,
            "Label present",
            "1 input(s) have no label or identifier.",
            [],
        )
        f2 = _finding(
            "Form inputs lack a programmatic label",
            Severity.HIGH,
            "accessibility",
            steps_p2,
            "Label present",
            "1 input(s) have no label or identifier.",
            [],
        )
        self.assertNotEqual(f1.id, f2.id)

    def test_security_headers_audited_once_per_target_origin(self):
        """Multi-page crawl of the same origin must not duplicate site-wide security header findings."""
        p1 = PageSnapshot("http://example.test/page1", "Page 1", 200, [], 0, 0, [], [], ["Header"], True, "en")
        p2 = PageSnapshot("http://example.test/page2", "Page 2", 200, [], 0, 0, [], [], ["Header"], True, "en")
        req = RunRequest(url="http://example.test/", security_authorized=True)
        findings = audit_pages(req, [p1, p2])

        pp_findings = [f for f in findings if f.id == "SEC-005-PP"]
        self.assertEqual(len(pp_findings), 1)

        csp_findings = [f for f in findings if f.id == "SEC-005-CSP"]
        self.assertEqual(len(csp_findings), 1)

    def test_https_detection_scenarios(self):
        """Verify transport encryption behavior across redirect and scheme combinations."""
        # 1. HTTPS URL without redirects -> No finding
        f_https = check_https_transport("https://example.com", "https://example.com")
        self.assertEqual(len(f_https), 0)

        # 2. HTTP URL without redirects -> Target is not using HTTPS
        f_http = check_https_transport("http://example.com", "http://example.com")
        self.assertEqual(len(f_http), 1)
        self.assertEqual(f_http[0].title, "Target is not using HTTPS")
        self.assertIn("unencrypted HTTP", f_http[0].actual)

        # 3. HTTP redirecting to HTTPS -> Upgraded to HTTPS, no finding
        f_upgrade = check_https_transport("http://example.com", "https://example.com")
        self.assertEqual(len(f_upgrade), 0)

        # 4. HTTPS redirecting to HTTP -> Downgraded, must flag
        f_downgrade = check_https_transport("https://example.com", "http://example.com")
        self.assertEqual(len(f_downgrade), 1)
        self.assertEqual(f_downgrade[0].title, "Target is not using HTTPS")
        self.assertIn("downgraded", f_downgrade[0].actual)

        # 5. Missing HSTS on HTTPS target -> SEC-005-HSTS present, but NO "Target is not using HTTPS"
        headers_no_hsts = {"content-type": "text/html"}
        hdr_findings = security_header_findings(headers_no_hsts, "https://example.com", configured_url="https://example.com")
        has_hsts_missing = any(f.id == "SEC-005-HSTS" for f in hdr_findings)
        has_not_using_https = any(f.title == "Target is not using HTTPS" for f in hdr_findings)
        self.assertTrue(has_hsts_missing)
        self.assertFalse(has_not_using_https)

    def test_api_discovery_scope_and_classification(self):
        """Verify API discovery filters off-origin endpoints and classifies public vs protected."""
        p1 = PageSnapshot(
            "http://example.test/",
            "Home",
            200,
            [], 0, 0, [], [], [], True, "en",
            api_urls=[
                "http://example.test/api/products",
                "http://example.test/assets/i18n/en.json",
                "https://github.com/external/repo/api",
                "http://example.test/api/admin/users",
            ],
        )
        discovered = discover_api_urls([p1], "http://example.test/")
        self.assertIn("http://example.test/api/products", discovered)
        self.assertIn("http://example.test/assets/i18n/en.json", discovered)
        self.assertIn("http://example.test/api/admin/users", discovered)
        self.assertNotIn("https://github.com/external/repo/api", discovered)

        # Public endpoints
        self.assertTrue(is_expected_public_endpoint("http://example.test/assets/i18n/en.json"))
        self.assertTrue(is_expected_public_endpoint("http://example.test/rest/languages"))
        self.assertTrue(is_expected_public_endpoint("http://example.test/api/products"))
        self.assertTrue(is_expected_public_endpoint("http://example.test/health"))

        # Protected endpoints
        self.assertTrue(is_protected_endpoint("http://example.test/api/admin/users"))
        self.assertTrue(is_protected_endpoint("http://example.test/rest/user/basket"))
        self.assertTrue(is_protected_endpoint("http://example.test/api/profile"))

    def test_spa_hash_route_preservation(self):
        """canonical_url must preserve SPA hash routes while stripping in-page anchors."""
        self.assertEqual(canonical_url("http://example.test/#/login"), "http://example.test/#/login")
        self.assertEqual(canonical_url("http://example.test/#/contact/"), "http://example.test/#/contact")
        self.assertEqual(canonical_url("http://example.test/page#section1"), "http://example.test/page")
        self.assertEqual(canonical_url("http://example.test/#top"), "http://example.test/")

    def test_accessibility_score_edge_cases(self):
        """compute_accessibility_score handles missing measurements and deduplicates repeated violations."""
        # Missing measurements / empty page list returns None
        self.assertIsNone(compute_accessibility_score([], pages=[]))

        # Backward compatibility with no pages passed and empty findings
        self.assertEqual(compute_accessibility_score([]), 100.0)

        # Repeated identical violations across pages do not stack deductions artificially
        f1 = Finding("A-1", "Images missing alt text", Severity.MEDIUM, "P2", "accessibility", ["Open p1"], "", "1 images missing alt", "", "", [])
        f2 = Finding("A-2", "Images missing alt text", Severity.MEDIUM, "P2", "accessibility", ["Open p2"], "", "1 images missing alt", "", "", [])
        score_single = compute_accessibility_score([f1])
        score_repeated = compute_accessibility_score([f1, f2])
        self.assertEqual(score_single, score_repeated)

    def test_functional_test_cases_evaluated_separately_from_findings(self):
        """Individual test cases must not fail globally due to unrelated security header findings."""
        from qa_agent.exports.reporting import _html_report, _junit, compute_test_metrics, evaluate_test_cases
        from qa_agent.logic.planner import create_test_plan

        req = RunRequest(
            url="http://example.test/",
            security_authorized=True,
            allow_active_security_probes=True,
        )
        snap = PageSnapshot(url="http://example.test/", title="Home", status=200, metrics={"load_ms": 150.0})
        plan = create_test_plan(req)

        # Introduce a single security header finding
        sec_header_finding = Finding(
            id="SEC-005-CSP",
            title="Missing Content-Security-Policy header",
            severity=Severity.MEDIUM,
            priority="P2",
            module="security_headers",
            steps_to_reproduce=["Inspect headers"],
            expected="CSP present",
            actual="Content-Security-Policy header is missing.",
            suggested_root_cause="CSP not configured.",
            suggested_fix="Add CSP header.",
            is_bug=True,
        )

        result = RunResult(
            request=req,
            pages=[snap],
            test_cases=plan,
            findings=[sec_header_finding],
            status="completed",
        )

        evaluate_test_cases(result)
        total, passed, failed, blocked = compute_test_metrics(result)
        self.assertEqual(total, len(plan))
        self.assertEqual(passed + failed + blocked, total)

        # Check SEC-005 failed, while SEC-001, SEC-002, SEC-003, SEC-004, SEC-006 passed
        sec_005 = next(t for t in result.test_cases if t.id == "SEC-005")
        self.assertEqual(sec_005.status, "failed")
        self.assertIn("Missing Content-Security-Policy", sec_005.actual)

        sec_004 = next(t for t in result.test_cases if t.id == "SEC-004")
        self.assertEqual(sec_004.status, "passed")
        self.assertIn("baseline validation confirmed no database error signatures", sec_004.actual)

        # Verify JUnit XML does not misattribute SEC-005 finding to SEC-001..SEC-004
        junit_bytes = _junit(result)
        junit_xml = junit_bytes.decode("utf-8")
        self.assertIn('<testcase name="SEC-005" classname="security"><failure', junit_xml)
        self.assertNotIn('<testcase name="SEC-004" classname="security"><failure', junit_xml)
        self.assertNotIn('<testcase name="SEC-001" classname="security"><failure', junit_xml)

        # HTML report must contain dedicated test cases table and separate findings table
        html = _html_report(result)
        self.assertIn("Automated & Functional Test Cases", html)
        self.assertIn("Security & Automated Findings", html)


if __name__ == "__main__":
    unittest.main()
