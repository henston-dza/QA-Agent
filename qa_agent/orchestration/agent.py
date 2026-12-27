"""Orchestrator: discovery → plan → audit → load → visual → functional → performance → report."""
from __future__ import annotations

import json
import logging
import time
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import Request

from qa_agent.core.database import sanitize_database_error, save_run
from qa_agent.core.models import Evidence, Finding, RunRequest, RunResult, Severity, TestCase
from qa_agent.core.redaction import redact_text, traceback_for_log
from qa_agent.exports.history import compare_with_previous
from qa_agent.exports.reporting import evaluate_test_cases, write_reports
from qa_agent.logic.guarded_http import guarded_urlopen
from qa_agent.logic.planner import create_test_plan
from qa_agent.logic.reasoning import HeuristicReasoner, OpenAIResponsesReasoner, configured_reasoner
from qa_agent.logic.risk import assess_risk
from qa_agent.logic.run_control import RunCancelled, RunControl, registry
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
from qa_agent.browsering.screenshots import count_evidence

logger = logging.getLogger(__name__)


def run(request: RunRequest, output_dir: str = "artifacts", browser: Any = None, control: RunControl | None = None) -> RunResult:
    """Execute a run. ``control`` receives progress and can cancel the run between two stages.

    A run that was registered, as every run of the server is, finds its control through its number.
    """
    control = control or registry.in_progress(request.run_id) or RunControl(request.run_id, request.url, getattr(request, "workflow_mode", "exploratory"))
    if getattr(request, "workflow_mode", "exploratory") != "autonomous":
        result = _run_exploratory(request, output_dir, browser, control)
        control.finish(result.status, (result.notes or [""])[-1] if result.status == "error" else "")
        return result
    return _run_autonomous(request, output_dir, browser, control)


def _run_autonomous(request: RunRequest, output_dir: str, browser: Any, control: RunControl) -> RunResult:
    # Phase 7: Unified Autonomous Execution Service
    from qa_agent.logic.autonomous_service import execute_autonomous_run
    return execute_autonomous_run(request, output_dir=output_dir, browser=browser, control=control)


def _run_exploratory(request: RunRequest, output_dir: str, browser: Any, control: RunControl) -> RunResult:
    control.update("Preparing the run", status="running", stage="preparing")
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
            _store(result)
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

        def report_page(url: str, explored: int) -> bool:
            control.update(f"Exploring page {explored + 1}: {url}", current_page=url, pages_explored=explored, evidence=count_evidence(evidence_dir))
            return control.cancel_requested

        control.checkpoint(f"Exploring {enriched.url}", stage="exploring")
        if hasattr(browser, "should_stop"):
            browser.should_stop = report_page
        try:
            result.pages = browser.explore(enriched, evidence_dir)
            control.checkpoint()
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
            control.checkpoint()  # stopped before the first page is not a failure
            result.notes.append(str(exc))
            result.status = "error"
            result.accessibility_score = None
            _store(result)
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

        control.checkpoint("Planning tests", stage="generating", pages_explored=len(result.pages))
        # ── 3. Test case generation ──────────────────────────────────────────────
        result.test_cases = create_test_plan(enriched, result.pages)
        try:
            result.ai_metadata = getattr(enriched, "ai_metadata", {}) or {}
        except Exception:
            pass

        control.checkpoint("Auditing pages and interfaces", stage="executing", scenarios_total=len(result.test_cases))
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
        control.checkpoint("Running functional tests", defects=len(result.findings))

        upcoming = iter(functional_cases)

        def report_tests(case: TestCase | None = None) -> bool:
            """Say how far the tests are, and which one is next if that is known. ``True`` means stop."""
            tests = [{"id": tc.id, "name": tc.title, "category": tc.category, "outcome": "not_run" if tc.status in ("pending", "running") else tc.status} for tc in result.test_cases]
            control.update(
                f"Testing: {case.title}" if case else "", scenarios=tests, scenarios_done=sum(t["outcome"] != "not_run" for t in tests), outcomes=dict(Counter(t["outcome"] for t in tests if t["outcome"] != "not_run")),
                evidence=count_evidence(evidence_dir), current_scenario={"id": case.id, "name": case.title, "category": case.category, "number": next(n for n, tc in enumerate(result.test_cases, 1) if tc is case)} if case else None,
            )
            return control.cancel_requested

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
                    engine.should_stop = report_tests
                    engine.run(result)
                except Exception as exc:
                    result.notes.append(f"Adaptive engine error: {str(exc)}")
            else:
                try:
                    from qa_agent.browsering.functional_executor import FunctionalExecutor
                    executor = FunctionalExecutor(enriched, evidence_dir)
                    # Asked before each test, in the order of the list.
                    executor.should_stop = lambda: report_tests(next(upcoming, None))
                    executor.execute_suite(functional_cases, browser=browser)
                except Exception as exc:
                    for tc in functional_cases:
                        if tc.status not in ("passed", "failed", "blocked"):
                            tc.mark_error(f"Functional executor error: {str(exc)}")
        report_tests()
        control.checkpoint()
        result.findings.extend(
            run_functional_tests(enriched, result.pages, evidence_dir)
        )

        control.checkpoint("Checking authorization", stage="verifying", defects=len(result.findings))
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

        control.update("Writing reports", stage="reporting")
        # ── 14. Report generation ─────────────────────────────────────────────────
        write_reports(result)

        # ── 15. Notifications ─────────────────────────────────────────────────────
        _send_notifications(result, enriched)

        return result
    except RunCancelled:
        result.status = "cancelled"
        result.notes.append("The run was cancelled. The results cover what had been done until then.")
        result.metrics.update(run_duration_s=round(time.perf_counter() - start, 2), pages_count=float(len(result.pages)), findings_count=float(len(result.findings)))
        result.accessibility_score = None
        for case in result.test_cases:
            if case.status == "pending":
                case.status, case.actual = "skipped", "Not executed: the run was cancelled."
        save_run(result, request.db_url)
        write_reports(result)
        return result
    except Exception as exc:
        logger.error("Run %s stopped unexpectedly:\n%s", result.run_id, traceback_for_log(exc, request.secrets()))
        elapsed = time.perf_counter() - start
        result.status = "error"
        result.accessibility_score = None
        result.notes.append(str(exc))
        result.metrics["run_duration_s"] = round(elapsed, 2)
        _store(result)
        try:
            write_reports(result)
        except Exception:
            pass
        return result


def _store(result: RunResult) -> None:
    """Keep a run that ended early in the history as well. Its reports are written even if the database does not answer."""
    try:
        save_run(result, result.request.db_url)
    except Exception as exc:
        logger.error("Run %s could not be stored in the history: %s", result.run_id, result.request.secrets().remove(sanitize_database_error(exc)))


def _send_notifications(result: RunResult, request: RunRequest) -> None:
    """Tell the configured addresses about the run. A message that cannot be delivered does not change the result."""
    messages = [(url, {
        "run_id": result.run_id,
        "status": result.status,
        "application": result.request.application_name,
        "findings": len(result.findings),
        "a11y_score": result.accessibility_score,
    }) for url in request.notification_webhooks]
    if request.jira_webhook_url:
        messages += [(request.jira_webhook_url, {
            "fields": {
                "summary": redact_text(f"[{finding.severity.value}] {finding.title}"),
                "description": redact_text(finding.actual),
                "priority": {"name": finding.priority},
            }
        }) for finding in result.findings if finding.severity.value in {"Critical", "High"}]
    for url, payload in messages:
        try:
            guarded_urlopen(Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST"))
        except Exception as exc:
            # The path of such an address often is its password, so only the host is named.
            logger.warning("The notification for run %s to %s was not delivered: %s", result.run_id, urlsplit(url).hostname, getattr(exc, "reason", "") or type(exc).__name__)


# ---------------------------------------------------------------------------
# Backward-compatible class wrapper (used by tests and CLI)
# ---------------------------------------------------------------------------

class AutonomousTestingAgent:
    """Class wrapper around module-level run() for backward compatibility."""

    def __init__(self, browser=None):
        self._browser = browser

    def run(self, request: RunRequest, output_dir: str = "artifacts") -> RunResult:
        return run(request, output_dir, browser=self._browser)
