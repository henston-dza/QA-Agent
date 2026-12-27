"""Turn the findings of the site test pipeline into the run result used by reports, API and database.

The detailed record goes to ``adaptive_telemetry["site_test"]``. Pages, test cases, findings and
coverage are filled in the formats that already existed, so older consumers keep working.
"""
from __future__ import annotations

from typing import Any

from qa_agent.core.models import Evidence, PageSnapshot, RunResult, StepResult, TestCase
from qa_agent.core.site_models import ElementDescriptor, IssueClass, PageUnderstanding, ScenarioOutcome, SiteModel, TestScenario
from qa_agent.core.wording import counted
from qa_agent.logic.defect_classifier import to_finding
from qa_agent.logic.site_test_pipeline import SiteTestPipeline

SCHEMA_VERSION = 1
_MAX_ELEMENTS_PER_PAGE = 120
_STATUS = {
    ScenarioOutcome.PASSED.value: "passed", ScenarioOutcome.FAILED.value: "failed", ScenarioOutcome.BLOCKED.value: "blocked",
    ScenarioOutcome.INCONCLUSIVE.value: "inconclusive", ScenarioOutcome.NOT_RUN.value: "skipped",
}


def _percent(part: int, whole: int) -> float:
    return round(100.0 * part / whole, 1) if whole else 0.0


def page_snapshot(page: PageUnderstanding) -> PageSnapshot:
    """Describe an explored page in the existing page format."""
    visible = page.visible_elements()
    links = [e.href for e in visible if e.role == "link" and e.href]
    return PageSnapshot(
        url=page.url, title=page.title, status=page.http_status, links=list(dict.fromkeys(links)), forms=len(page.forms), buttons=sum(1 for e in visible if e.role == "button"),
        headings=[h["text"] if isinstance(h, dict) else str(h) for h in page.headings][:40], language=page.language, metrics={"load_ms": page.load_ms} if page.load_ms else {},
        screenshot=page.screenshot or None, nav_links=list(dict.fromkeys(e.href for e in visible if e.href and e.landmark == "navigation")),
        interactive_elements=[{"role": e.role, "name": e.display_name, "selector": e.primary_selector, "purpose": e.purpose} for e in visible[:_MAX_ELEMENTS_PER_PAGE]],
        accessibility_violations=[{"rule": str(i["rule"]), "detail": str(i["detail"])} for i in page.accessibility_issues],
        auth_status="authenticated" if page.requires_auth else "anonymous",
    )


def _element(el: ElementDescriptor) -> dict[str, Any]:
    return {
        "id": el.element_id, "role": el.role, "name": el.display_name, "purpose": el.purpose, "risk": el.risk, "selector": el.primary_selector, "locator": el.locators[0].strategy if el.locators else "",
        "required": el.required, "revealed_by": el.revealed_by, "disabled": el.disabled, "frame": el.frame,
    }


def _page(page: PageUnderstanding) -> dict[str, Any]:
    visible = page.visible_elements()
    names = {e.element_id: e.display_name for e in page.elements}
    return {
        "url": page.url, "title": page.title, "status": page.http_status, "type": page.classification.page_type, "type_confidence": page.classification.confidence,
        "type_evidence": page.classification.evidence, "depth": page.depth, "reached_via": page.reached_via, "requires_auth": page.requires_auth, "screenshot": page.screenshot, "load_ms": page.load_ms,
        "element_count": len(visible), "elements": [_element(e) for e in visible[:_MAX_ELEMENTS_PER_PAGE]], "elements_omitted": max(0, len(visible) - _MAX_ELEMENTS_PER_PAGE),
        "forms": [{"purpose": f.purpose, "name": f.name, "fields": [names.get(i, i) for i in f.field_ids], "required": [names.get(i, i) for i in f.required_field_ids], "submit": names.get(f.submit_id, "")} for f in page.forms],
        "collections": [{"kind": c.kind, "count": c.count} for c in page.collections],
        "behaviours": [{"trigger": b["trigger"], "effect": b["effect"], "revealed_elements": b.get("revealed_elements", 0)} for b in page.behaviours],
        "form_steps": [{"control": names.get(s["control"], ""), "fields": [names.get(i, i) for i in s["values"]], "revealed_elements": s.get("revealed", 0)} for s in page.form_steps],
        "accessibility_issues": page.accessibility_issues, "rendering_issues": page.rendering_issues,
    }


def _site(site: SiteModel) -> dict[str, Any]:
    return {
        "base_url": site.base_url, "pages": [_page(p) for p in site.pages], "navigation_graph": site.navigation_graph, "frameworks": site.frameworks, "is_spa": site.is_spa,
        "capabilities": {name: {k: v for k, v in entry.items() if k != "element_ids"} for name, entry in site.capabilities.items()}, "dismissed_overlays": site.dismissed_overlays, "stop_reason": site.stop_reason, "duration_ms": site.duration_ms, "analyses_reused": site.analyses_reused,
        "links_checked": sum(1 for c in site.link_checks if c.checked), "links_broken": sum(1 for c in site.link_checks if c.checked and not c.ok and c.status in (404, 410)),
    }


def _exercised(scenarios: list[TestScenario]) -> set[tuple[str, str]]:
    """Elements of scenarios that ran to a verdict, as (page, element). Ids are only unique per page."""
    judged = (ScenarioOutcome.PASSED.value, ScenarioOutcome.FAILED.value)
    return {(s.page_url, e) for s in scenarios if s.outcome in judged for e in s.source_element_ids}


def coverage(pipeline: SiteTestPipeline) -> dict[str, Any]:
    """What was tested and what was not. Percentages refer to what was discovered, never to the whole site."""
    site, scenarios = pipeline.site, pipeline.scenarios
    counts = pipeline.outcome_counts()
    skipped_urls = {e["url"] for e in site.not_explored if e["reason"] != "left the authorized origin"}
    known_pages = len({p.url for p in site.pages}) + len(skipped_urls - {p.url for p in site.pages})
    elements = {(p.url, e.element_id) for p in site.pages for e in p.visible_elements() if not e.disabled}
    exercised = _exercised(scenarios) & elements
    edges = {tuple(e) for e in site.navigation_graph}
    pages_by_url = {p.url: p for p in site.pages}
    walked = {edge for edge in edges if edge[1] in pages_by_url}
    judged = counts["passed"] + counts["failed"]
    checks = [c for s in scenarios for step in s.step_results for c in step.get("checks", [])]

    not_tested = [{"item": e["url"], "reason": e["reason"]} for e in site.not_explored]
    for scenario in scenarios:
        if scenario.outcome in (ScenarioOutcome.BLOCKED.value, ScenarioOutcome.INCONCLUSIVE.value, ScenarioOutcome.NOT_RUN.value):
            not_tested.append({"item": scenario.name, "reason": scenario.outcome_reason or "Not executed"})
    if pipeline.dropped_scenarios:
        not_tested.append({"item": f"{pipeline.dropped_scenarios} further scenarios", "reason": "Similar ones were executed, or the limit of scenarios per run was reached."})
    untested = sorted(name for name, entry in site.capabilities.items() if not entry["scenario_ids"])
    if untested:
        not_tested.append({"item": "Capabilities without a scenario: " + ", ".join(n.replace("_", " ") for n in untested), "reason": "Recognised, but no safe and meaningful check could be derived."})

    page_pct, element_pct, edge_pct = _percent(len(pages_by_url), known_pages), _percent(len(exercised), len(elements)), _percent(len(walked), len(edges))
    return {
        "page_coverage_pct": page_pct, "element_coverage_pct": element_pct, "transition_coverage_pct": edge_pct, "assertion_pass_rate_pct": _percent(sum(1 for c in checks if c["passed"]), len(checks)),
        "metrics": {
            "disclaimer": "Percentages relate to what this run discovered. Parts of the site that were not discovered are not included, so 100% does not mean that the whole site was tested.",
            "visited_pages": len(pages_by_url), "discovered_pages": known_pages, "exercised_interactive_elements": len(exercised), "observed_interactive_elements": len(elements),
            "discovered_transitions": len(edges), "verified_transitions": len(walked), "attempted_transitions": len(walked), "untested_transitions": len(edges) - len(walked),
            "assertions_executed": len(checks), "assertions_passed": sum(1 for c in checks if c["passed"]), "page_coverage_pct": page_pct, "element_coverage_pct": element_pct, "transition_coverage_pct": edge_pct,
        },
        "scenarios_judged": judged, "not_tested": not_tested[:200], "not_tested_total": len(not_tested),
    }


def _recovery(scenarios: list[TestScenario]) -> dict[str, Any]:
    attempts = [{"scenario_id": s.scenario_id, "scenario": s.name, **entry} for s in scenarios for entry in s.recovery_attempts]
    tried = [a for a in attempts if a["strategy"] and a["outcome"] in ("recovered", "did_not_help")]
    by_strategy: dict[str, dict[str, int]] = {}
    for attempt in tried:
        entry = by_strategy.setdefault(attempt["strategy"], {"attempted": 0, "recovered": 0})
        entry["attempted"] += 1
        entry["recovered"] += attempt["outcome"] == "recovered"
    recovered = sum(1 for a in tried if a["outcome"] == "recovered")
    return {
        "attempts": attempts, "attempted": len(tried), "recovered": recovered, "success_rate_pct": _percent(recovered, len(tried)) if tried else None,
        "by_strategy": by_strategy, "declined": sum(1 for a in attempts if a["outcome"] in ("not_attempted", "rejected")),
    }


def _headline_metrics(pipeline: SiteTestPipeline, recovery: dict[str, Any], defects: list[Any]) -> dict[str, float]:
    """The numbers that lists and trends need, stored with the run so nobody has to read the full record for them."""
    confirmed = sum(1 for d in defects if d.classification == IssueClass.CONFIRMED_DEFECT.value)
    return {
        **{f"scenarios_{name}": float(count) for name, count in pipeline.outcome_counts().items()}, "confirmed_defects": float(confirmed), "suspected_defects": float(len(defects) - confirmed),
        "recoveries_attempted": float(recovery["attempted"]), "recoveries_succeeded": float(recovery["recovered"]), "capabilities_count": float(len(pipeline.site.capabilities)),
    }


_OUTCOME_WORDS = {"passed": "passed", "failed": "failed", "blocked": "blocked by safety rules", "inconclusive": "inconclusive", "not_run": "not run"}


def _summary(pipeline: SiteTestPipeline, cov: dict[str, Any], recovery: dict[str, Any], defects: list[Any]) -> str:
    counts, site = pipeline.outcome_counts(), pipeline.site
    confirmed = sum(1 for d in defects if d.classification == IssueClass.CONFIRMED_DEFECT.value)
    outcomes = ", ".join(f"{counts[name]} {words}" for name, words in _OUTCOME_WORDS.items() if counts[name])
    parts = [
        f"Found {counted(len(site.pages), 'page')} with {counted(len(site.capabilities), 'kind')} of functionality.",
        f"Derived {counted(len(pipeline.scenarios), 'scenario')}: {outcomes}." if outcomes else "No scenario could be derived.",
        f"Recorded {counted(confirmed, 'confirmed defect')} and {counted(len(defects) - confirmed, 'suspected defect')}." if defects else "Recorded no defect.",
    ]
    if recovery["attempted"]:
        parts.append(f"{recovery['recovered']} of {counted(recovery['attempted'], 'recovery attempt')} reached the original objective.")
    if untested := cov["not_tested_total"]:
        parts.append(f"{counted(untested, 'item')} {'was' if untested == 1 else 'were'} not tested, for the reasons listed.")
    return " ".join(parts)


def _test_case(scenario: TestScenario, run_id: str) -> TestCase:
    failed = scenario.outcome == ScenarioOutcome.FAILED.value
    evidence = [Evidence(kind="screenshot", path=scenario.screenshot, detail="Page when the scenario ended")] if scenario.screenshot else []
    return TestCase(
        id=scenario.scenario_id, title=scenario.name, category=scenario.category, priority="P1" if scenario.priority <= 10 else "P2" if scenario.priority <= 40 else "P3", steps=scenario.steps,
        expected="; ".join(scenario.expected_results), status=_STATUS[scenario.outcome], actual=scenario.outcome_reason, evidence=evidence, description=scenario.objective, preconditions=scenario.preconditions,
        step_results=[
            StepResult(step_number=n, description=s["name"], action=s["action"], expected_state="; ".join(c["condition"].replace("_", " ") for c in s["checks"]), actual_state=s["message"], status=s["status"], duration_ms=s["duration_ms"])
            for n, s in enumerate(scenario.step_results, 1)
        ],
        duration_ms=scenario.duration_ms, page_url=scenario.page_url, failure_reason=scenario.outcome_reason if failed else "", failure_diagnosis=scenario.issue_class,
        linked_finding_id=scenario.defect_ids[0] if scenario.defect_ids else None, provenance="heuristic", rationale=scenario.risk.reason, source_observation=scenario.source_evidence, run_id=run_id,
        retry_count=sum(1 for e in scenario.recovery_attempts if e["outcome"] in ("recovered", "did_not_help")), execution_id=scenario.execution_id,
        auth_status="authenticated" if scenario.required_state.get("authenticated") else "anonymous",
    )


def fill_result(result: RunResult, pipeline: SiteTestPipeline) -> None:
    """Write everything the pipeline learned into ``result``."""
    defects = pipeline.classifier.defects()
    cov = coverage(pipeline)
    recovery = _recovery(pipeline.scenarios)
    result.pages.extend(page_snapshot(p) for p in pipeline.site.pages)
    result.flow_graph = [list(e) for e in pipeline.site.navigation_graph]
    result.test_cases.extend(_test_case(s, result.run_id) for s in pipeline.scenarios)
    result.findings.extend(to_finding(d) for d in defects)
    result.notes.extend(pipeline.notes)
    result.coverage = cov
    result.metrics.update(_headline_metrics(pipeline, recovery, defects))
    result.healing_events = [
        {"timestamp": "", "strategy": a["strategy"], "original_locator": a["analysis"].get("what_failed", ""), "healed_locator": a["detail"], "success": a["outcome"] == "recovered", "confidence": None, "scenario_id": a["scenario_id"]}
        for a in recovery["attempts"] if a["strategy"]
    ]
    if pipeline.runner.quarantined:
        result.notes.append(f"The effect of an action could not be confirmed in {', '.join(pipeline.runner.quarantined)}. It was quarantined and not repeated; check the application before running it again.")
    result.adaptive_telemetry["site_test"] = {
        "schema": SCHEMA_VERSION, "summary": _summary(pipeline, cov, recovery, defects), "site": _site(pipeline.site), "scenarios": [s.to_dict() for s in pipeline.scenarios],
        "scenario_counts": pipeline.outcome_counts(), "rejected_scenarios": pipeline.rejected_scenarios, "defects": [d.to_dict() for d in defects], "other_issues": pipeline.classifier.other_issues,
        "recovery": recovery, "sign_in": pipeline.sign_in_status, "quarantined": pipeline.runner.quarantined, "timings": pipeline.timings,
    }
