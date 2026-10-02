import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from qa_agent.agent import AutonomousTestingAgent
from qa_agent.core.models import Finding, PageSnapshot, RunRequest, RunResult, Severity, TestCase as PlannedTestCase
from qa_agent.exports.reporting import _html_report, _junit, compute_test_metrics, write_reports
from qa_agent.testing.audits import audit_pages, classify_wcag_level, compute_accessibility_score
from qa_agent.testing.performance import performance_findings


class MockStatusBrowser:
    def __init__(self, status: int | None, html_title: str = "Error"):
        self.status = status
        self.html_title = html_title
        self.flow_graph: list = []

    def explore(self, request: RunRequest, evidence_dir: Path) -> list[PageSnapshot]:
        evidence_dir.mkdir(parents=True, exist_ok=True)
        return [
            PageSnapshot(
                url=request.url,
                title=self.html_title,
                status=self.status,
                links=[],
                forms=0,
                buttons=0,
                inputs=[],
                images=[{"src": "err.png", "alt": ""}],
                headings=["Error"],
                has_main_landmark=False,
                language="",
                metrics={"load_ms": 5000, "lcp_ms": 3000, "tti_ms": 4000, "cls_score": 0.2, "cpu_percent": 90},
                screenshot=None,
                headers={"server": "nginx"},
                browser="chromium",
                api_urls=[],
                console_errors=["Failed to load resource: 503"],
                failed_requests=["https://example.test/app.js: 503"],
                accessibility_violations=[{"id": "color-contrast", "impact": "critical"}],
            )
        ]


class TargetAvailabilityTests(unittest.TestCase):
    def test_http_503_target_stops_downstream_audits(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            browser = MockStatusBrowser(503, "503 Service Unavailable")
            request = RunRequest(url="https://example.test", description="Test 503")
            result = AutonomousTestingAgent(browser).run(request, tmpdir)

            # Status should be error/blocked
            self.assertIn(result.status, {"error", "blocked"})

            # Should have ONE availability finding describing the 503
            self.assertEqual(len(result.findings), 1)
            nav_finding = result.findings[0]
            self.assertEqual(nav_finding.module, "navigation")
            self.assertIn("503", nav_finding.actual)

            # No false accessibility or security-header findings from 503 page
            a11y_findings = [f for f in result.findings if f.module == "accessibility"]
            sec_findings = [f for f in result.findings if f.module == "security"]
            self.assertEqual(len(a11y_findings), 0)
            self.assertEqual(len(sec_findings), 0)

            # Accessibility score should be None (not assessed / blocked), not 0.0 or 90/100
            self.assertIsNone(result.accessibility_score)
            self.assertEqual(classify_wcag_level(result.accessibility_score), "N/A")

            # HTML report must NOT display 0/100 for accessibility
            html = _html_report(result)
            self.assertNotIn("0/100", html)
            self.assertIn("<strong>N/A</strong><span>A11y score <span class='badge'>N/A</span></span>", html)

            # Notes explain application testing was blocked
            self.assertTrue(any("blocked" in n.lower() for n in result.notes))

            # Test metrics invariant
            total, passed, failed, blocked = compute_test_metrics(result)
            self.assertEqual(total, len(result.test_cases))
            self.assertEqual(passed, 0)
            self.assertEqual(failed, 1)
            self.assertEqual(blocked, total - 1)
            self.assertEqual(passed + failed + blocked, total)

    def test_http_500_target_stops_downstream_audits(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            browser = MockStatusBrowser(500, "500 Internal Server Error")
            request = RunRequest(url="https://example.test", description="Test 500")
            result = AutonomousTestingAgent(browser).run(request, tmpdir)

            self.assertIn(result.status, {"error", "blocked"})
            self.assertEqual(len(result.findings), 1)
            self.assertEqual(result.findings[0].module, "navigation")
            self.assertIn("500", result.findings[0].actual)
            self.assertIsNone(result.accessibility_score)

            html = _html_report(result)
            self.assertNotIn("0/100", html)
            self.assertIn("<strong>N/A</strong>", html)

            total, passed, failed, blocked = compute_test_metrics(result)
            self.assertEqual(passed, 0)
            self.assertEqual(failed, 1)
            self.assertEqual(passed + failed + blocked, total)

    def test_http_404_target_stops_downstream_audits(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            browser = MockStatusBrowser(404, "404 Not Found")
            request = RunRequest(url="https://example.test", description="Test 404")
            result = AutonomousTestingAgent(browser).run(request, tmpdir)

            self.assertIn(result.status, {"error", "blocked"})
            self.assertEqual(len(result.findings), 1)
            self.assertEqual(result.findings[0].module, "navigation")
            self.assertIn("404", result.findings[0].actual)
            self.assertIsNone(result.accessibility_score)

            html = _html_report(result)
            self.assertNotIn("0/100", html)
            self.assertIn("<strong>N/A</strong>", html)

            total, passed, failed, blocked = compute_test_metrics(result)
            self.assertEqual(passed, 0)
            self.assertEqual(failed, 1)
            self.assertEqual(passed + failed + blocked, total)

    def test_healthy_http_200_target_normal_execution(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            browser = MockStatusBrowser(200, "Healthy App")
            request = RunRequest(url="https://example.test", description="Test 200")
            result = AutonomousTestingAgent(browser).run(request, tmpdir)

            self.assertEqual(result.status, "completed")
            self.assertGreater(len(result.findings), 1)
            self.assertIsNotNone(result.accessibility_score)
            self.assertGreaterEqual(result.accessibility_score, 0.0)

            html = _html_report(result)
            self.assertIn(f"{result.accessibility_score:.0f}/100", html)

            total, passed, failed, blocked = compute_test_metrics(result)
            self.assertGreaterEqual(passed, 0)
            self.assertGreaterEqual(failed, 0)
            self.assertGreaterEqual(blocked, 0)
            self.assertEqual(passed + failed + blocked, total)

    def test_defensive_audit_isolation_on_error_snapshot(self):
        snap = PageSnapshot(
            url="https://example.test/err",
            title="503 Error",
            status=503,
            links=["https://example.test/retry"],
            forms=1,
            buttons=1,
            inputs=[{"name": "", "id": "", "type": "text", "label": "", "required": "true"}],
            images=[{"src": "err.png", "alt": ""}],
            headings=["Error"],
            has_main_landmark=False,
            language="",
            metrics={"load_ms": 6000, "lcp_ms": 3500},
            screenshot=None,
            headers={},
            browser="chromium",
        )
        req = RunRequest(url="https://example.test", security_authorized=True)
        findings = audit_pages(req, [snap])

        # Only navigation finding emitted, no a11y, perf, or sec header findings from 503
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].module, "navigation")

        # Performance findings should also skip 503 snapshot
        perf = performance_findings([snap], req)
        self.assertEqual(len(perf), 0)

        # Accessibility score should be None (not assessed / blocked) with navigation failure
        score = compute_accessibility_score(findings)
        self.assertIsNone(score)
        self.assertEqual(classify_wcag_level(score), "N/A")

    def test_metrics_invariant_with_excessive_findings(self):
        req = RunRequest(url="https://example.test")
        result = RunResult(
            request=req,
            status="completed",
            test_cases=[
                PlannedTestCase("NAV-001", "Nav", "functional", "high", [], ""),
                PlannedTestCase("A11Y-001", "A11y", "accessibility", "medium", [], ""),
                PlannedTestCase("PERF-001", "Perf", "performance", "medium", [], ""),
                PlannedTestCase("VIS-001", "Vis", "visual", "medium", [], ""),
                PlannedTestCase("SEC-001", "Sec", "security", "high", [], ""),
            ],
            findings=[
                Finding(f"F-{i}", f"Finding {i}", Severity.MEDIUM, "P2", "accessibility", [], "", "", "", "")
                for i in range(15)
            ],
        )
        total, passed, failed, blocked = compute_test_metrics(result)
        self.assertEqual(total, 5)
        self.assertGreaterEqual(passed, 0)
        self.assertGreaterEqual(failed, 0)
        self.assertGreaterEqual(blocked, 0)
        self.assertEqual(passed + failed + blocked, total)

        # Ensure HTML report has non-negative passed count
        html = _html_report(result)
        self.assertNotIn(">-", html)  # No negative numbers rendered in cards
        self.assertIn(f"<strong>{passed}</strong><span>Passed</span>", html)

        # Ensure JUnit XML has valid attributes
        junit_bytes = _junit(result)
        root = ElementTree.fromstring(junit_bytes)
        self.assertEqual(root.attrib.get("tests"), str(total))
        self.assertEqual(root.attrib.get("failures"), str(failed))
        self.assertLessEqual(int(root.attrib.get("failures")), int(root.attrib.get("tests")))
