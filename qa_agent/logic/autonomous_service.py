"""Shared Autonomous Execution Service.

The single entry point for autonomous runs, used by the API, the CLI and the agent:

1. Validate the target and prepare the run.
2. Open guarded, isolated browser sessions.
3. Explore, generate, execute and verify (:class:`SiteTestPipeline`).
4. Build the capability profile, test cases, findings and coverage.
5. Persist the run and write the reports.

A run always ends with a stored result, also when the target is unavailable, when it was cancelled
or when something unexpected happened on the way.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from playwright.sync_api import sync_playwright

from qa_agent.browsering.sessions import BrowserSessions, start_browser
from qa_agent.core.database import save_run
from qa_agent.core.models import (
    Finding, FunctionalAction, ReadOnlyAssurance, RunRequest, RunResult, Severity, SideEffectClassification, SynthesizedWorkflow, SynthesizedWorkflowStep, WorkflowStepType,
)
from qa_agent.core.redaction import redact_text, traceback_for_log
from qa_agent.exports.history import compare_with_previous
from qa_agent.exports.reporting import write_reports
from qa_agent.logic.capability_discovery import CapabilityDiscoveryEngine, snapshot_from_html
from qa_agent.logic.multi_strategy_orchestrator import MultiStrategyOrchestrator
from qa_agent.logic.risk import assess_risk
from qa_agent.logic.run_control import RunCancelled, RunControl, registry
from qa_agent.logic.safety import leads_to_this_computer, safety_check
from qa_agent.logic.site_capabilities import enrich_profile
from qa_agent.logic.site_results import fill_result
from qa_agent.logic.site_test_pipeline import SiteTestPipeline
from qa_agent.testing.audits import compute_accessibility_score

logger = logging.getLogger("qa_agent.autonomous_service")


def _build_fallback_navigation_workflow(target_url: str) -> SynthesizedWorkflow:
    """Minimal read-only check, used when no scenario could be executed."""
    open_page = SynthesizedWorkflowStep(
        step_id="step_nav_root", name="Navigate to Target Application", step_type=WorkflowStepType.NAVIGATION.value, action=FunctionalAction(action="navigate", selector=target_url),
        side_effect=SideEffectClassification.LOCATION_CHANGE.value, read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )
    verify = SynthesizedWorkflowStep(
        step_id="step_verify_content", name="Verify Application Readiness", step_type=WorkflowStepType.ASSERTION.value, action=FunctionalAction(action="assert_visible", selector="body"),
        side_effect=SideEffectClassification.NO_INTERACTION.value, read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value, prerequisites=["step_nav_root"],
    )
    return SynthesizedWorkflow(
        workflow_id=f"WF-NAV-ROOT-{uuid4().hex[:6]}", name="Application Navigation & Structural Integrity", description=f"Validate accessibility and structural DOM readiness for {target_url}",
        objective=f"Verify structural navigation and DOM readiness for {target_url}", category="navigation", steps={"step_nav_root": open_page, "step_verify_content": verify}, root_step_ids=["step_nav_root"],
        read_only=True, read_only_assurance=ReadOnlyAssurance.CONFIRMED_READ_ONLY.value,
    )


def execute_autonomous_run(request: RunRequest, output_dir: str = "artifacts", browser: Any = None, control: RunControl | None = None) -> RunResult:
    """Test the website at ``request.url`` and return the stored result.

    ``browser`` may be a Playwright browser, context or page; without it a browser is started.
    ``control`` receives progress and can cancel the run.
    """
    run_id = request.run_id or f"run_{uuid4().hex[:12]}"
    execution_id = f"exec_{uuid4().hex[:12]}"
    control = control or registry.in_progress(run_id) or RunControl(run_id, request.url, "autonomous")
    control.update("Preparing the run", status="running", stage="preparing")
    result = RunResult(request=request, run_id=run_id, execution_id=execution_id, workflow_mode="autonomous", output_dir=output_dir, status="running")
    evidence_dir = result.artifact_dir / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()

    safety_issues = safety_check(request)
    if safety_issues:
        result.notes.extend(safety_issues)
        result.status = "blocked"
        result.accessibility_score = None
        write_reports(result)
        save_run(result, request.db_url)
        control.finish("blocked", "; ".join(safety_issues))
        return result

    try:
        if browser is None:
            with sync_playwright() as playwright:
                own_browser = start_browser(playwright.chromium, request.url, request.headless)
                try:
                    _test_site(result, own_browser, evidence_dir, control)
                finally:
                    own_browser.close()
        elif hasattr(browser, "new_page") or hasattr(browser, "goto"):
            _test_site(result, browser, evidence_dir, control)
        else:
            raise TypeError(f"Unsupported browser object passed to autonomous service: {type(browser)}")
    except TypeError:
        control.finish("error", "Unsupported browser object")
        raise
    except Exception as exc:  # for example a browser that cannot be started
        logger.error("Run %s could not be carried out:\n%s", run_id, traceback_for_log(exc, request.secrets()))
        result.status = "error"
        result.notes.append(f"The run could not be carried out: {redact_text(str(exc)).splitlines()[0][:300]}")
    try:
        control.update("Writing reports", stage="reporting")
        _finish_result(result, started)
    except Exception as exc:
        control.finish("error", redact_text(str(exc)))
        raise
    control.finish(result.status, "" if result.status != "error" else (result.notes or [""])[-1])
    return result


def _test_site(result: RunResult, browser: Any, evidence_dir: Path, control: RunControl) -> None:
    """Run the pipeline in guarded sessions and transfer what it learned, however it ended."""
    request = result.request
    is_page = not hasattr(browser, "new_page")
    sessions = BrowserSessions(
        request.url, request.allow_mutations, browser=None if is_page else browser, page=browser if is_page else None,
        excluded_paths=request.excluded_paths, allow_loopback=leads_to_this_computer(request.url, request.run_id),
    )
    pipeline = SiteTestPipeline(request, sessions, control, run_id=result.run_id, execution_id=result.execution_id, evidence_dir=evidence_dir)
    ended, first = "", None
    try:
        pipeline.run()
        first = pipeline.runner.first_report
        if first is None and not pipeline.unavailable_reason:
            result.notes.append("No scenario could be executed; only the availability of the start page was verified.")
            first = MultiStrategyOrchestrator(base_url=request.url, db_url=request.db_url).orchestrate(
                _build_fallback_navigation_workflow(request.url), page=sessions.main.page, run_id=result.run_id, execution_id=result.execution_id)
    except RunCancelled:
        ended = "cancelled"
        result.notes.append("The run was cancelled. The results cover what had been done until then.")
    except Exception as exc:
        logger.error("Run %s stopped unexpectedly:\n%s", result.run_id, traceback_for_log(exc, request.secrets()))
        ended = "error"
        result.notes.append(f"The run stopped unexpectedly: {redact_text(str(exc)).splitlines()[0][:300]}. The results cover what had been done until then.")
    finally:
        sessions.close()

    fill_result(result, pipeline)
    profile = CapabilityDiscoveryEngine(base_url=request.url).discover_capabilities(snapshot_from_html(pipeline.start_html or "<html><body></body></html>", url=request.url))
    result.ai_metadata["capability_profile"] = enrich_profile(profile, pipeline.site).to_dict()
    first = first or pipeline.runner.first_report
    if first is not None:
        result.adaptive_telemetry.update(workflow_orchestration_report=first.to_dict(), orchestration_id=first.execution_id, final_status=first.final_status)

    if not ended and pipeline.unavailable_reason:
        ended = "error"
        _report_unavailable(result, pipeline.unavailable_reason)
    result.status = ended or _status(pipeline.outcome_counts())


def _status(counts: dict[str, int]) -> str:
    """``completed`` means that the site was tested, not that it is free of defects."""
    if counts["passed"] == 0 and counts["failed"] > 0:
        return "failed"
    if counts["passed"] == 0 and counts["blocked"] > 0 and counts["inconclusive"] == 0:
        return "blocked"
    return "completed"


def _report_unavailable(result: RunResult, reason: str) -> None:
    url = result.request.url
    result.notes.append(f"Target unavailable: {reason}")
    result.findings.append(Finding(
        id=f"NAV-ERR-{uuid4().hex[:4]}", title=f"Target Application Unavailable ({url})", severity=Severity.HIGH, priority="P1", module="navigation", steps_to_reproduce=[f"Navigate to {url}"],
        expected="The target application responds with HTTP 200 OK and readable content.", actual=reason,
        suggested_root_cause="Application server is offline, network is unreachable, or URL is invalid.", suggested_fix="Verify application URL and host connectivity.",
    ))


def _finish_result(result: RunResult, started: float) -> None:
    loads = [p.metrics["load_ms"] for p in result.pages if p.metrics.get("load_ms")]
    result.metrics.update(
        run_duration_s=round(time.perf_counter() - started, 2), pages_count=float(len(result.pages)), findings_count=float(len(result.findings)), test_cases_count=float(len(result.test_cases)),
    )
    if loads:
        result.metrics["average_load_ms"] = round(sum(loads) / len(loads), 1)
    result.accessibility_score = compute_accessibility_score(result.findings) if result.pages else None
    result.risk_assessment = assess_risk(result.findings, len(result.test_cases))
    result.regression = compare_with_previous(result)
    save_run(result, result.request.db_url)
    write_reports(result)
