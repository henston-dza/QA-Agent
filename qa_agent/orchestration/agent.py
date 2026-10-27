"""Orchestrator: discovery → plan → audit → load → visual → functional → performance → report."""
from __future__ import annotations

import time
from pathlib import Path

from qa_agent.core.database import save_run
from qa_agent.core.models import Evidence, Finding, RunRequest, RunResult, Severity
from qa_agent.exports.history import compare_with_previous
from qa_agent.exports.reporting import evaluate_test_cases, write_reports
from qa_agent.logic.planner import create_test_plan
from qa_agent.logic.reasoning import HeuristicReasoner, OpenAIResponsesReasoner, configured_reasoner
from qa_agent.logic.risk import assess_risk
from qa_agent.logic.safety import safety_check
from qa_agent.testing.api import api_smoke_test
from qa_agent.testing.audits import audit_pages, compute_accessibility_score
from qa_agent.testing.authorization import run_authorization_tests
from qa_agent.testing.functional import run_functional_tests
from qa_agent.testing.load import run_k6_smoke
from qa_agent.testing.performance import performance_findings
from qa_agent.testing.sensitive_data_probe import probe_sensitive_data
from qa_agent.testing.sqli_probe import probe_sqli
from qa_agent.testing.verification import verify_database
from qa_agent.testing.visual import compare_against_baseline
from qa_agent.testing.xss_probe import probe_xss
from qa_agent.browsering.browser import BrowserUnavailable


def run(request: RunRequest, output_dir: str = "artifacts", browser: Any = None) -> RunResult:
    result = RunResult(request=request, output_dir=output_dir, status="running")
    evidence_dir = result.artifact_dir / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    start = time.perf_counter()
    try:
        # ── 0. Safety guard ──────────────────────────────────────────────────────
        safety_issues = safety_check(request)
        if safety_issues:
            result.notes.extend(safety_issues)
            result.status = "blocked"
            result.accessibility_score = None
            write_reports(result)
            return result

        # ── 1. AI enrichment (optional) ──────────────────────────────────────────
        enriched = request
        reasoner = configured_reasoner(enriched)

        # ── 2. Browser discovery ─────────────────────────────────────────────────
        if browser is None:
            import qa_agent.browser as browser_module
            PlaywrightBrowser = browser_module.PlaywrightBrowser
            browser = PlaywrightBrowser()

        try:
            result.pages = browser.explore(enriched, evidence_dir)
            result.flow_graph = browser.flow_graph
            # Attach AI metadata from request, if present
            try:
                result.ai_metadata = getattr(enriched, 'ai_metadata', None) or {}
            except Exception:
                result.ai_metadata = {}
            # Collect any healing events attached to page objects during exploration
            for p in result.pages:
                try:
                    # page objects may have _healing_events appended during exploration
                    if hasattr(p, 'healing_events') and not p.healing_events:
                        # some browser code attached events to the underlying page object
                        pass
                except Exception:
                    pass
            # Aggregate decision events and healing events from snapshots
            for snap in result.pages:
                if getattr(snap, 'healing_events', None):
                    result.healing_events.extend(snap.healing_events)
                if getattr(snap, 'action_history', None):
                    result.decision_events.extend(snap.action_history)
        except BrowserUnavailable as exc:
            result.notes.append(str(exc))
            result.status = "error"
            result.accessibility_score = None
            write_reports(result)
            return result

        # ── 2b. Target availability gate ──────────────────────────────────────────
        entry_page = result.pages[0] if result.pages else None
        target_status = entry_page.status if entry_page else None
        is_unavailable = (
            not result.pages
            or target_status is None
            or (isinstance(target_status, int) and (target_status < 200 or target_status >= 400))
        )

        if is_unavailable:
            status_desc = f"HTTP {target_status}" if target_status else "No usable HTTP response"
            severity = Severity.HIGH if (target_status and target_status < 500) else Severity.CRITICAL
            availability_finding = Finding(
                id=f"NAV-{target_status or 'ERR'}",
                title=f"Target Application Unavailable ({status_desc})",
                severity=severity,
                priority="P1",
                module="navigation",
                steps_to_reproduce=[f"Navigate to {enriched.url}"],
                expected="The target application responds with HTTP 200 OK and valid application content.",
                actual=f"Received {status_desc} from {enriched.url}.",
                suggested_root_cause=f"The application server is unavailable, returned an error response ({status_desc}), or could not establish a usable page.",
                suggested_fix="Verify the application service is running, accessible, and correctly configured in the target environment.",
                evidence=[
                    Evidence("screenshot", entry_page.screenshot or "", enriched.url),
                    Evidence("network", detail=f"Response status: {target_status}"),
                ] if entry_page else [Evidence("network", detail=f"Failed to reach {enriched.url}")],
                is_bug=True,
            )
            result.findings = [reasoner.enrich(availability_finding, f"Application: {enriched.application_name}; URL: {enriched.url}")]
            result.test_cases = create_test_plan(enriched)
            result.notes.append(
                f"Target application at {enriched.url} is unavailable ({status_desc}). "
                "Application-level testing (accessibility, functional, performance, security, and visual audits) was blocked."
            )
            elapsed = time.perf_counter() - start
            result.metrics["run_duration_s"] = round(elapsed, 2)
            result.metrics["pages_count"] = float(len(result.pages))
            result.metrics["findings_count"] = float(len(result.findings))
            if result.pages:
                result.metrics["average_load_ms"] = sum(
                    p.metrics.get("load_ms", 0) for p in result.pages
                ) / len(result.pages)
            result.accessibility_score = None
            result.risk_assessment = assess_risk(result.findings, len(result.test_cases))
            result.regression = compare_with_previous(result)
            result.status = "error" if (target_status and target_status >= 500) or target_status is None else "blocked"
            evaluate_test_cases(result)
            try:
                save_run(result, enriched.db_url)
            except Exception:
                pass
            write_reports(result)
            _send_notifications(result, enriched)
            return result

        # ── 3. Test case generation ──────────────────────────────────────────────
        result.test_cases = create_test_plan(enriched, result.pages)
        try:
            result.ai_metadata = getattr(enriched, "ai_metadata", {}) or {}
        except Exception:
            pass

        # ── 4. Page audits (a11y, performance, security headers, CSRF, rate-limit, file upload) ──
        result.findings.extend(audit_pages(enriched, result.pages))

        # ── 5. API smoke tests (latency, auth probe, invalid payloads, authz) ────
        result.findings.extend(api_smoke_test(enriched, result.pages))

        # ── 6. Load testing (k6 + optional Locust) ───────────────────────────────
        load_findings, load_notes = run_k6_smoke(enriched, evidence_dir)
        result.findings.extend(load_findings)
        result.notes.extend(load_notes)

        # ── 7. Visual regression (light + dark mode, CLS) ───────────────────────
        vis_findings, vis_notes = compare_against_baseline(
            result.pages, enriched.baseline_dir, version=enriched.baseline_version,
            approve=enriched.approve_visual_baseline,
        )
        result.findings.extend(vis_findings)
        result.notes.extend(vis_notes)

        # ── 8. Extended performance analysis (TTI, CLS, CPU, slow resources) ─────
        result.findings.extend(performance_findings(result.pages, enriched))

        # ── 9. Functional testing (genuine Playwright test execution + existing functional probes) ──
        functional_cases = [tc for tc in result.test_cases if tc.id.startswith("FUNC-")]
        if functional_cases:
            if getattr(enriched, "adaptive_mode", False):
                try:
                    from qa_agent.logic.adaptive_engine import AdaptiveExecutionEngine
                    engine = AdaptiveExecutionEngine(
                        request=enriched,
                        evidence_dir=evidence_dir,
                        browser=browser,
                        db_url=enriched.db_url,
                        config=getattr(enriched, "adaptive_config", None),
                    )
                    engine.run(result)
                except Exception as exc:
                    result.notes.append(f"Adaptive engine error: {str(exc)}")
            else:
                try:
                    from qa_agent.browsering.functional_executor import FunctionalExecutor
                    executor = FunctionalExecutor(enriched, evidence_dir)
                    executor.execute_suite(functional_cases, browser=browser)
                except Exception as exc:
                    for tc in functional_cases:
                        if tc.status not in ("passed", "failed", "blocked"):
                            tc.mark_error(f"Functional executor error: {str(exc)}")
        result.findings.extend(
            run_functional_tests(enriched, result.pages, evidence_dir)
        )

        # ── 9b. Authorization testing (role comparison, direct URL, API authz) ──
        result.findings.extend(
            run_authorization_tests(enriched, result.pages, evidence_dir)
        )

        result.findings.extend(verify_database(enriched))

        # Give the selected reasoning provider a chance to improve evidence-based triage.
        result.findings = [
            reasoner.enrich(finding, f"Application: {enriched.application_name}; URL: {enriched.url}")
            for finding in result.findings
        ]

        # ── 10. Metrics ──────────────────────────────────────────────────────────
        elapsed = time.perf_counter() - start
        result.metrics["run_duration_s"] = round(elapsed, 2)
        result.metrics["pages_count"] = float(len(result.pages))
        result.metrics["findings_count"] = float(len(result.findings))
        if result.pages:
            result.metrics["average_load_ms"] = sum(
                p.metrics.get("load_ms", 0) for p in result.pages
            ) / len(result.pages)

        # ── 11. Accessibility score ───────────────────────────────────────────────
        result.accessibility_score = compute_accessibility_score(result.findings)
        result.risk_assessment = assess_risk(result.findings, len(result.test_cases))

        # ── 12. Regression detection ─────────────────────────────────────────────
        result.regression = compare_with_previous(result)

        # ── 13. Persist to database ───────────────────────────────────────────────
        result.status = "completed"
        evaluate_test_cases(result)

        # ── Coverage Intelligence (Phase 5) ───────────────────────────────────────
        try:
            from qa_agent.logic.coverage import analyze_coverage
            result.coverage = analyze_coverage(result, enriched, reasoner)
        except Exception as cov_exc:
            result.coverage = {"error": str(cov_exc)}

        try:
            save_run(result, enriched.db_url)
        except Exception:
            pass

        # ── 14. Report generation ─────────────────────────────────────────────────
        write_reports(result)

        # ── 15. Notifications ─────────────────────────────────────────────────────
        _send_notifications(result, enriched)

        return result
    except Exception as exc:
        elapsed = time.perf_counter() - start
        result.status = "error"
        result.accessibility_score = None
        result.notes.append(str(exc))
        result.metrics["run_duration_s"] = round(elapsed, 2)
        try:
            write_reports(result)
        except Exception:
            pass
        return result


def _send_notifications(result: RunResult, request: RunRequest) -> None:
    for url in request.notification_webhooks:
        try:
            from urllib.request import Request, urlopen
            import json
            payload = json.dumps({
                "run_id": result.run_id,
                "status": result.status,
                "application": result.request.application_name,
                "findings": len(result.findings),
                "a11y_score": result.accessibility_score,
            }).encode()
            req = Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
            urlopen(req, timeout=10)
        except Exception:
            pass

    if request.jira_webhook_url:
        for finding in result.findings:
            if finding.severity.value in {"Critical", "High"}:
                try:
                    from urllib.request import Request, urlopen
                    import json
                    payload = json.dumps({
                        "fields": {
                            "summary": f"[{finding.severity.value}] {finding.title}",
                            "description": finding.actual,
                            "priority": {"name": finding.priority},
                        }
                    }).encode()
                    req = Request(
                        request.jira_webhook_url, data=payload,
                        headers={"Content-Type": "application/json"}, method="POST",
                    )
                    urlopen(req, timeout=10)
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Backward-compatible class wrapper (used by tests and CLI)
# ---------------------------------------------------------------------------

class AutonomousTestingAgent:
    """Class wrapper around module-level run() for backward compatibility."""

    def __init__(self, browser=None):
        self._browser = browser

    def run(self, request: RunRequest, output_dir: str = "artifacts") -> RunResult:
        return run(request, output_dir, browser=self._browser)
