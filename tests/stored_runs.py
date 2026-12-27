"""Results of test runs with every part a real one has, made without a browser."""
from __future__ import annotations

from typing import Any

from qa_agent.core.models import Finding, PageSnapshot, RunRequest, RunResult, Severity, TestCase
from qa_agent.core.site_models import DefectRecord, ScenarioOutcome, SiteModel, TestScenario
from qa_agent.logic import site_results

CONFIRMED, SUSPECTED = "confirmed_defect", "suspected_defect"


def finding(number: int, title: str, severity: str = "medium", actual: str = "It does not") -> Finding:
    return Finding(f"F-{number}", title, Severity(severity.capitalize()), "P1", "functional", ["Open the page"], "It works", actual, "Unknown", "Repair it")


def defect(number: int, title: str, severity: str, classification: str, url: str, screenshot: str = "") -> DefectRecord:
    return DefectRecord(
        f"DEF-{number}", title, f"{title}.", "functional", severity, classification, url, ["Open the page"], "It works", "It does not", [{"type": "dom", "detail": "seen", "source": "main"}],
        screenshot, "2026-01-05T10:00:00+00:00", 2, 0.9, "It was repeated.", "SCN-1", [url],
    )


def scenario(number: int, name: str, outcome: str, url: str, reason: str = "") -> TestScenario:
    return TestScenario(f"SCN-{number}", name, "Confirm what the page promises", "navigation", page_url=url, steps=["Open the page"], expected_results=["The page is shown"], outcome=outcome, outcome_reason=reason)


def failed_step(outcome: str, words: str = "The menu did not open.") -> dict[str, Any]:
    """What the engine notes about a step that failed at first. ``outcome`` is what became of it."""
    return {
        "step_id": "S1", "strategy": "" if outcome == "not_attempted" else "dynamic_settling", "outcome": outcome, "detail": words,
        "analysis": {
            "what_failed": words, "why": words, "safe_to_retry": outcome in ("recovered", "did_not_help"), "retry_reason": "The outcome is uncertain", "failure_kind": "unknown",
            "application_changed": False, "change_summary": "", "element_state": "ready",
        },
    }


def site_test(url: str, defects: list[DefectRecord], scenarios: list[TestScenario]) -> dict[str, Any]:
    """The record of an autonomous run, in the form in which it is stored."""
    counts = {outcome.value: sum(entry.outcome == outcome.value for entry in scenarios) for outcome in ScenarioOutcome}
    return {
        "schema": site_results.SCHEMA_VERSION, "summary": "Found 1 page.", "site": site_results._site(SiteModel(url)), "scenarios": [entry.to_dict() for entry in scenarios], "scenario_counts": counts,
        "rejected_scenarios": [], "defects": [entry.to_dict() for entry in defects], "other_issues": [], "quarantined": [], "timings": {}, "sign_in": "not_requested",
        "recovery": site_results._recovery(scenarios),
    }


def result(
    run_id: str, url: str, folder: str, *, mode: str = "exploratory", status: str = "completed", name: str = "", findings: list[Finding] = (), site: dict[str, Any] | None = None, tests: tuple[str, ...] = (),
    pages: int = 0, score: float | None = None, metrics: dict[str, float] | None = None, coverage: dict[str, Any] | None = None,
) -> RunResult:
    return RunResult(
        RunRequest(url=url, application_name=name or run_id, workflow_mode=mode), run_id, status, [PageSnapshot(f"{url}/{n}", f"Page {n}", 200) for n in range(pages)],
        [TestCase(f"T-{n}", f"Test {n}", status=outcome) for n, outcome in enumerate(tests)], list(findings), metrics=metrics or {}, accessibility_score=score, output_dir=folder, coverage=coverage or {},
        adaptive_telemetry={"site_test": site} if site else {},
    )
