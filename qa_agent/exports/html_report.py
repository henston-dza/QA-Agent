"""The HTML report of a run, section by section. ``report_page`` holds its look, ``site_report`` the site test."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from qa_agent.core.models import Evidence, RunResult, TestCase
from qa_agent.core.wording import counted
from qa_agent.exports.flow_graph import flow_graph_svg
from qa_agent.exports.report_page import Figure, Section, cards, entry, items, label, link, page, pillars, table, tag, text
from qa_agent.exports.reporting import _generate_mermaid_graph, _portable, compute_functional_metrics
from qa_agent.exports.site_report import site_figures, site_sections, site_test_of
from qa_agent.testing.audits import classify_wcag_level

_NOT_RECORDED = "N/A — Not recorded"
_ORIGINS = {"ai_generated": "AI Generated", "heuristic": "Heuristic"}
_RUN_STATUS = {"error": "Stopped"}


def render(result: RunResult) -> str:
    site = site_test_of(result)
    sections = [
        *(site_sections(result, site) if site else []),
        # The sections of the site test already say this in more detail for each scenario and defect.
        *([] if site and not any(t.id.startswith("FUNC-") for t in result.test_cases) else [_functional(result)]),
        _adaptive(result),
        _coverage(result),
        *([] if site else [_test_cases(result), _findings(result)]),
        _accessibility(result),
        _flow_graph(result),
        *([] if site else [_pages(result), _evidence(result)]),
        _safety(result),
        _notes(result),
        _comparison(result),
        _risk(result),
        *([] if site else [_decisions(result), _healing(result)]),
    ]
    name = result.request.application_name
    created = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC").lstrip("0")
    return page(f"{name}: test report {result.run_id}", name, _intro(result, site), [s for s in sections if s], f"Report of {result.run_id}, created on {created}.")


# ---------------------------------------------------------------------------
# Top of the report
# ---------------------------------------------------------------------------

def _intro(result: RunResult, site: dict[str, Any] | None) -> str:
    request = result.request
    facts = [
        tag(result.status, run_status(result)), text(label(result.workflow_mode)), link(request.url), f"Environment: {text(request.environment)}", f"<code>{text(result.run_id)}</code>",
        f"Duration: {duration}" if (duration := run_duration(result)) else "",
    ]
    lead, results = headline(result, site)
    return (
        "<p class='facts'>" + "".join(f"<span>{fact}</span>" for fact in facts if fact) + "</p>"
        + f"<p class='lead'>{text(lead)}</p>" + pillars(results) + "".join(cards(group) for group in figures_of(result, site))
    )


def run_status(result: RunResult) -> str:
    return _RUN_STATUS.get(result.status) or label(result.status)


def run_duration(result: RunResult) -> str:
    seconds = result.metrics.get("run_duration_s")
    if not seconds:
        return ""
    whole = round(seconds)
    return f"{whole // 60} min {whole % 60} s" if whole >= 60 else f"{seconds:.1f} s"


def headline(result: RunResult, site: dict[str, Any] | None) -> tuple[str, list[tuple[str, str]]]:
    """The run in one sentence, and ``(name, state)`` of each scenario or test."""
    if site:
        return site["summary"], [(s["name"], s["outcome"]) for s in site["scenarios"]]
    tests = [(t.title, t.status) for t in result.test_cases]
    if not result.pages:
        return "No page could be tested.", tests
    passed = sum(1 for _, state in tests if state == "passed")
    return f"{counted(len(result.pages), 'page')} visited, {passed} of {counted(len(tests), 'test')} passed, {counted(len(result.findings), 'finding')} reported.", tests


def figures_of(result: RunResult, site: dict[str, Any] | None) -> list[list[Figure]]:
    """The figures at the top, in groups."""
    by_severity = [(sum(1 for f in result.findings if f.severity.value == name), name) for name in ("Critical", "High", "Medium", "Low", "Informational")]
    load = result.metrics.get("average_load_ms")
    risk = _risk_record(result)
    level = str(risk["level"]) if risk.get("level") else "Low" if risk.get("score") is not None else _NOT_RECORDED
    score = str(risk["score"]) if risk.get("score") is not None else _NOT_RECORDED
    counts = [] if site else [(len(result.pages), "Pages explored"), (len(result.test_cases), "Planned checks"), (len(result.findings), "Findings")]
    return [*([site_figures(site)] if site else []), [*counts, *by_severity], [
        (f"{load:.0f} ms" if load else "N/A", "Avg page load"), (_average(result, "lcp_ms"), "Avg LCP"), (_average(result, "tti_ms"), "Avg TTI"),
        (_accessibility_score(result), "A11y score", classify_wcag_level(result.accessibility_score)), (level, f"Risk score {score}"),
    ]]


def _average(result: RunResult, name: str) -> str:
    """Browsers that do not deliver a measurement leave 0 behind."""
    values = [p.metrics[name] for p in result.pages if p.metrics.get(name)]
    return f"{sum(values) / len(values):.0f} ms" if values else "N/A"


def _accessibility_score(result: RunResult) -> str:
    return f"{result.accessibility_score:.0f}/100" if result.accessibility_score is not None else "N/A"


def _risk_record(result: RunResult) -> dict[str, Any]:
    return result.risk_assessment if isinstance(result.risk_assessment, dict) else {}


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def _functional(result: RunResult) -> Section:
    m = compute_functional_metrics(result.test_cases)
    figures = cards([
        (m["total"], "Total Functional"), (m["passed"], "Passed"), (m["failed"], "Failed"), (m["blocked"], "Blocked"), (m["errors"], "Errors"),
        (f"{m['pass_rate']}%", f"Pass Rate ({m['passed']}/{m['executed']} executed)"), (f"{m['duration_ms'] / 1000.0:.2f}s", "Total Duration"),
        (m["provenance_ai_generated"], "AI-Generated"), (m["provenance_heuristic"], "Heuristic"), (m["provenance_predefined"], "Predefined"),
    ])
    cases = [t for t in result.test_cases if t.id.startswith("FUNC-")] or result.test_cases
    rows = [[
        f"<code>{text(t.id)}</code>", _test_description(t), f"{text(label(t.category))}<small>{_ORIGINS.get(t.provenance, 'Predefined')}</small>", tag(t.status), f"{t.duration_ms / 1000:.1f} s" if t.duration_ms else "",
        f"{sum(1 for a in t.assertion_results if a.passed)} of {len(t.assertion_results)}<small>passed</small>" if t.assertion_results else "none", _test_outcome(t, _links(t.evidence, result)),
    ] for t in cases]
    return Section(
        "Functional End-to-End Tests",
        _discovery(result) + figures
        + table(["ID", "Test Case", "Category", "Status", "Duration", "Assertions", "Result and Evidence"], rows, "No functional test cases executed.", wide=(1, 6), numbers=(4,)),
        short="Functional tests",
    )


def _test_description(t: TestCase) -> str:
    extra = "".join(f"<small>{part}</small>" for part in (
        text(t.description) if t.description else "", f"Rationale: {text(t.rationale)}" if t.rationale else "", f"Observation: <code>{text(t.source_observation)}</code>" if t.source_observation else "",
    ) if part)
    if t.step_results:
        rows = [[str(s.step_number), text(s.description), f"<code>{text(s.action)}</code>", text(s.expected_state), text(s.actual_state), tag(s.status)] for s in t.step_results]
        extra += f"<details><summary>View {len(rows)} Steps &amp; States</summary>{table(['#', 'Step', 'Action', 'Expected State', 'Actual State', 'Status'], rows, '')}</details>"
    return f"<strong>{text(t.title)}</strong>{extra}"


def _test_outcome(t: TestCase, evidence_html: str) -> str:
    """What happened. Reason and diagnosis often repeat the same message; it is written once."""
    actual, reason = t.actual or "—", t.failure_reason or ""
    diagnosis = (t.failure_diagnosis or "").removeprefix(f"Assertion: {reason}").strip(" |")
    if re.fullmatch(r"[a-z_]+", diagnosis):
        diagnosis = label(diagnosis)
    notes = (("Reason", "" if reason in actual else reason), ("Diagnosis", diagnosis), ("Cleanup Warning", t.cleanup_error))
    return text(actual) + "".join(f"<small>{name}: {text(value)}</small>" for name, value in notes if value) + (f"<small>{evidence_html}</small>" if evidence_html else "")


def _links(evidence: list[Evidence], result: RunResult) -> str:
    return " ".join(link(_portable(e.path, result.artifact_dir), e.kind) for e in evidence if e.path)


def _discovery(result: RunResult) -> str:
    """What became of the test ideas of the reasoning step."""
    metadata = result.ai_metadata or result.request.ai_metadata or {}
    counts = metadata.get("discovery_telemetry") if isinstance(metadata, dict) else None
    if not isinstance(counts, dict) or not counts:
        return ""
    names = (("candidate_count", "AI Candidates"), ("accepted_count", "Accepted"), ("rejected_count", "Rejected Unsafe/Invalid"), ("deduplicated_count", "Deduplicated"))
    return "<h3>Autonomous Test Discovery Telemetry</h3>" + cards([(counts.get(key, 0), name) for key, name in names]) + "<h3>Results</h3>"


def _test_cases(result: RunResult) -> Section:
    rows = [[f"<code>{text(t.id)}</code>", text(t.title), text(label(t.category)), tag(t.status), text(t.expected), text(t.actual or "—")] for t in result.test_cases]
    return Section(
        f"Automated & Functional Test Cases ({len(rows)})", table(["ID", "Title", "Category", "Status", "Expected result", "Actual result"], rows, "No test cases planned.", wide=(1, 4, 5)), short="Test cases",
    )


def _findings(result: RunResult) -> Section:
    rows = [[f"<code>{text(f.id)}</code>", tag(f.severity.value.lower(), f.severity.value), text(label(f.module)), text(f.title), text(f.actual[:120])] for f in result.findings]
    hint = "<p class='muted'>Each finding was observed once. Check it before you treat it as a defect.</p>" if rows and result.workflow_mode != "autonomous" else ""
    return Section(f"Security & Automated Findings ({len(rows)})", hint + table(["ID", "Severity", "Module", "Title", "Actual result"], rows, "No automated findings.", wide=(3, 4)), short="Findings")


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------

def coverage_figures(result: RunResult) -> list[Figure]:
    cov = result.coverage if isinstance(result.coverage, dict) else {}
    m = cov.get("metrics") or {}
    return [
        (f"{cov.get('page_coverage_pct', 0.0)}%", f"Page Coverage ({m.get('visited_pages', 0)}/{m.get('discovered_pages', 0)} routes)"),
        (f"{cov.get('element_coverage_pct', 0.0)}%", f"Element Coverage ({m.get('exercised_interactive_elements', 0)}/{m.get('observed_interactive_elements', 0)} controls)"),
        (f"{cov.get('transition_coverage_pct', 0.0)}%", f"Transition Coverage ({m.get('verified_transitions', 0)}/{m.get('discovered_transitions', 0)} transitions)"),
        (f"{cov.get('assertion_pass_rate_pct', 0.0)}%", f"Assertion Pass Rate ({m.get('assertions_passed', 0)}/{m.get('assertions_executed', 0)} assertions)"),
    ] if m else []


def _coverage(result: RunResult) -> Section | None:
    cov = result.coverage if isinstance(result.coverage, dict) else {}
    m = cov.get("metrics") or {}
    if not m:
        return None
    gaps, edges, proposed, gains = (cov.get(key) or [] for key in ("gaps", "edges", "recommended_tests", "incremental_gains"))
    figures = cards(coverage_figures(result))
    partition = cards([
        (m.get("verified_transitions", 0), "Latest Verified"), (m.get("failed_transitions", 0), "Latest Failed"), (m.get("unexpected_transitions", 0), "Unexpected"),
        (m.get("inconclusive_transitions", 0), "Inconclusive"), (m.get("blocked_transitions", 0), "Blocked"), (m.get("untested_transitions", 0), "Untested"),
    ])
    gain_rows = [[
        f"<code>{text(g.get('test_id', ''))}</code>", text(label(g.get("provenance", ""))), tag(g.get("status", "")), "Yes" if g.get("credit_awarded") else "No",
        str(len(g.get("newly_verified_transitions", []))), str(len(g.get("newly_exercised_elements", []))), text(g.get("credit_summary", "")),
    ] for g in gains[:25]]
    gap_rows = [[
        f"<code>{text(g.get('id', ''))}</code>", text(label(g.get("category", ""))), text(g.get("target", "")), f"{text(label(g.get('priority', '')))} ({text(g.get('score', 0))})", "<br>".join(text(r) for r in g.get("reasons", [])),
    ] for g in gaps[:10]]
    test_rows = [[
        f"<code>{text(t.get('id', ''))}</code>", text(label(t.get("provenance", ""))), text(t.get("title", "")), text(label(t.get("priority", ""))), text(t.get("rationale", "")), text(t.get("expected", "")),
    ] for t in proposed]
    edge_rows = [[
        _state(e.get("source", "")), _state(e.get("target", "")), text(label(e.get("trigger_action", ""))) + (f"<small>{text(e['trigger_label'])}</small>" if e.get("trigger_label") else ""),
        tag(e.get("status", "")) + (f"<small>Latest: {text(label(e['latest_outcome']))}</small>" if e.get("latest_outcome") else ""),
        f"{text(e['successful_attempts'])} of {text(e['total_attempts'])}" if e.get("total_attempts") else "none", text(e.get("evidence", "")),
    ] for e in edges[:25]]
    transitions = "" if not m.get("discovered_transitions") and not edges else (
        f"<h3>Transition State Partition ({text(m.get('discovered_transitions', 0))} discovered)<small>Lifecycle Aggregate Attempted: {text(m.get('attempted_transitions', 0))}. "
        f"Historical Execution Attempts: {text(m.get('total_execution_attempts', 0))}"
        + (f" (Success Rate: {text(m.get('historical_transition_success_rate_pct', 0.0))}%)" if m.get("total_execution_attempts") else "") + f"</small></h3>{partition}"
    )
    parts = [
        ("Incremental Coverage Gains", gains, "What each test added to the coverage, as opposed to repeating what was already covered.",
         table(["Test ID", "Provenance", "Status", "Counted", "New Transitions", "New Elements", "What It Added"], gain_rows, "No incremental coverage events recorded.", wide=(6,), numbers=(4, 5))),
        ("Prioritized Coverage Gaps", gaps, "Untested interactions, ordered by their weight for the journey. They are candidates for a test, not defects.",
         table(["Gap ID", "Category", "Target Route / Interaction", "Priority (Score)", "Reasons"], gap_rows, "No critical coverage gaps identified.", wide=(2, 4))),
        ("Recommended Risk-Based Tests", proposed, "", table(["Test ID", "Provenance", "Title", "Priority", "Rationale (Coverage Gap Addressed)", "Expected Outcome"], test_rows, "No additional tests proposed.", wide=(2, 4, 5))),
        ("Application Transitions", edges, "", table(["From", "To", "Trigger", "Status", "Successful Attempts", "Evidence"], edge_rows, "No state transitions recorded.", wide=(5,))),
    ]
    # Runs of the site test do not measure transitions; empty tables about them would say nothing.
    shown = [p for p in parts if p[1]] if site_test_of(result) else parts
    details = "".join(f"<h3>{title} ({len(entries)})</h3>" + (f"<p class='muted'>{hint}</p>" if hint else "") + body for title, entries, hint, body in shown)
    return Section("Application Coverage Intelligence", f"<p class='muted'>{text(m.get('disclaimer', ''))}</p>{figures}{transitions}{details}", short="Coverage")


def _state(state: Any) -> str:
    """Recorded states are named ``address::auth=anonymous::fp=…``. Show the address and what else tells them apart."""
    address, *facts = str(state).split("::")
    known = dict(fact.partition("=")[::2] for fact in facts)
    sign_in = {"anonymous": "not signed in", "authenticated": "signed in"}.get(known.get("auth", ""), "")
    note = ", ".join(part for part in (sign_in, f"state {known['fp']}" if known.get("fp") else "") if part)
    return text(address) + (f"<small>{text(note)}</small>" if note else "")


def _adaptive(result: RunResult) -> Section | None:
    """The coverage-guided loop of the exploratory mode. Runs of the site test keep other records here."""
    record = result.adaptive_telemetry if isinstance(result.adaptive_telemetry, dict) else {}
    if not record or "site_test" in record:
        return None
    reason = str(record.get("termination_reason", "unknown"))
    budget = record.get("budget_consumption") or {}

    def used(done_key: str, limit_key: str, budget_key: str, *aliases: str) -> tuple[float, float]:
        done = float(next((record[k] for k in (done_key, *aliases) if record.get(k)), 0) or 0)
        limit = float(record.get(limit_key) or 0)
        spent, _, allowed = str(budget.get(budget_key, "")).partition("/")
        try:
            return done or float(spent or 0) if budget_key == "elapsed_seconds" else done, limit or float(allowed or 0)
        except ValueError:
            return done, limit

    rounds, actions, seconds = used("iterations_completed", "max_iterations", "iterations", "iterations_executed"), used("browser_actions_executed", "max_browser_actions", "browser_actions"), used("time_elapsed_seconds", "max_execution_time_seconds", "elapsed_seconds")
    created = record.get("candidates_generated", record.get("total_candidates_generated", 0))
    selected = record.get("candidates_selected", record.get("candidates_selected_count", 0))
    figures = cards([
        (f"{rounds[0]:.0f} / {rounds[1]:.0f}", "Iterations"), (f"{actions[0]:.0f} / {actions[1]:.0f}", "Browser Actions"), (f"{seconds[0]:.1f}s / {seconds[1]:.0f}s", "Elapsed Time"), (f"{selected} / {created}", "Candidates Selected / Generated"),
    ])
    decisions = [
        [text(trace.get("iteration", 0)), f"<code>{text(c.get('test_id') or str(c.get('test_signature', ''))[:16])}</code>", f"{float(c.get('total_score') or 0):.4f}", text(label(c.get("readiness_state", ""))), tag(c.get("decision", "")), text(c.get("reason", ""))]
        for trace in (record.get("iteration_traces") or record.get("iteration_decision_traces") or [])[-10:] for c in (trace.get("candidates") or [])[:10]
    ]
    return Section(
        "Coverage-Guided Adaptive Exploration (Phase 6.5)",
        figures + f"<p>Stopping Status: <code>{text(reason.upper())}</code></p><p>{text(record.get('termination_explanation', ''))}</p><h3>Adaptive Coverage Progression</h3>{_progression(record)}"
        + "<h3>Prioritization &amp; Execution Decision Trace</h3><p class='muted'>The latest decisions about candidates: score, readiness and budget.</p>"
        + table(["Iteration", "Candidate Target", "Score", "Readiness", "Decision", "Reason & Rationale"], decisions, "No candidate decisions recorded.", wide=(5,), numbers=(2,)),
        short="Adaptive exploration",
    )


def _progression(record: dict[str, Any]) -> str:
    before, after, change = (record.get(key) or {} for key in ("initial_coverage", "final_coverage", "coverage_delta"))
    rows = []
    for name, key, done, total in (
        ("Page Route Coverage", "page_coverage_pct", "visited_pages", "discovered_pages"), ("Interactive Element Coverage", "element_coverage_pct", "exercised_interactive_elements", "observed_interactive_elements"),
        ("State Transition Coverage", "transition_coverage_pct", "verified_transitions", "discovered_transitions"),
    ):
        first, last = float(before.get(key, change.get(f"initial_{key}", 0)) or 0), float(after.get(key, change.get(f"final_{key}", 0)) or 0)
        share = [f" ({source[done]}/{source[total]})" if done in source and total in source else "" for source in (before, after)]
        rows.append([name, f"{first:.1f}%{share[0]}", f"{last:.1f}%{share[1]}", f"{float(change.get(f'delta_{key}', last - first) or 0):+.1f}%"])
    return table(["Dimension", "Initial Baseline", "Final Achieved", "Coverage Delta"], rows, "")


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

def _accessibility(result: RunResult) -> Section:
    visited = items(f"{p.url} — {p.title or 'Untitled'} ({p.status or 'no status'})" for p in result.pages) if result.pages else "<p class='muted'>No pages assessed.</p>"
    return Section(
        "Accessibility Assessment",
        f"<p>Automated score: <strong>{_accessibility_score(result)}</strong> <span class='badge'>{text(classify_wcag_level(result.accessibility_score))}</span></p>"
        "<p class='muted'>Automated checks can detect about 30 to 40% of the WCAG criteria. They are no proof of complete WCAG conformance or legal compliance.</p>"
        f"<details class='entry'><summary>Pages Assessed for Accessibility ({len(result.pages)})</summary><div class='entry-body'>{visited}</div></details>",
        short="Accessibility",
    )


def _flow_graph(result: RunResult) -> Section:
    drawing, left_out = flow_graph_svg(result.flow_graph, {p.url: p.title or "" for p in result.pages})
    if not drawing:
        return Section("Application Flow Graph", "<p class='muted'>No page transitions recorded.</p>", short="Flow graph")
    rest = f"<p class='muted'>{left_out} more pages are not drawn.</p>" if left_out else ""
    source = entry("Source of the graph for Mermaid", f"<pre>{text(_generate_mermaid_graph(result))}</pre>")
    return Section("Application Flow Graph", f"<div class='graph scroll'>{drawing}</div>{rest}{source}", short="Flow graph")


def _pages(result: RunResult) -> Section:
    def shots(p: Any) -> str:
        files = ((p.screenshot, "Screenshot"), (p.dark_screenshot, "Screenshot in dark mode"))
        return " ".join(f"<img src='{text(_portable(path, result.artifact_dir))}' width='120' alt='{name}'>" for path, name in files if path)

    rows = [[f"{link(p.url, p.title or p.url)}<small>{text(p.url)}</small>", text(p.status or "no response"), text(p.browser), shots(p)] for p in result.pages]
    return Section("Pages Explored", table(["Page", "Response", "Browser", "Screenshots"], rows, "No page could be explored.", wide=(0,)), short="Pages")


def _evidence(result: RunResult) -> Section:
    entries = [entry(f"<code>{text(f.id)}</code> {text(f.title)}", "".join(f"<p><strong>{text(label(e.kind))}</strong>: {_proof(e, result)}</p>" for e in f.evidence)) for f in result.findings if f.evidence]
    return Section("Evidence", "".join(entries) or "<p class='muted'>No evidence attachments.</p>")


def _proof(e: Evidence, result: RunResult) -> str:
    path = _portable(e.path, result.artifact_dir)
    return link(path) if path else text(e.detail)


# ---------------------------------------------------------------------------
# About the run
# ---------------------------------------------------------------------------

def _safety(result: RunResult) -> Section:
    request, autonomous = result.request, result.workflow_mode == "autonomous"
    risk = _risk_record(result)
    statements = [
        "Target scope and origin verification: " + {"error": "Target unreachable", "blocked": "Nothing was tested; the notes give the reason"}.get(result.status, "Passed"),
        "Credential redaction: Active",
        "Changes to data: " + ("Allowed for this run by the person who started it" if request.allow_mutations else "Not allowed for this run"),
        *(["Payments and deletions: Never carried out by autonomous runs"] if autonomous else []),
        *([f"Visual regression risk: {risk['visual_risk']}"] if risk.get("visual_risk") else []),
    ]
    return Section("Safety and Compliance Verification", items(statements), short="Safety")


def _notes(result: RunResult) -> Section | None:
    return Section("Safety Notes", items(result.notes), short="Notes") if result.notes else None


def _comparison(result: RunResult) -> Section:
    record = result.regression or {}
    if record.get("previous_run"):
        body = (
            f"<p>Compared with <code>{text(record['previous_run'])}</code>, the previous run of this website in the same mode:</p>"
            + cards([(record.get("new_findings", "0"), "New findings"), (record.get("resolved_findings", "0"), "No longer observed")])
            + "<p class='muted'>A finding that is not seen again may be fixed. It is no proof.</p>"
        )
    else:
        reason = {"no prior run": "There is no earlier run of this website in the same mode to compare with."}.get(str(record.get("status", "")), str(record.get("status") or "No comparison was recorded."))
        body = f"<p>{text(label(reason))}</p>"
    return Section("Regression vs Previous Run", body, short="Comparison")


def _risk(result: RunResult) -> Section:
    risk = _risk_record(result)
    if risk.get("score") is None and not risk.get("level"):
        return Section("Risk Assessment", "<p class='muted'>No risk assessment was recorded.</p>", short="Risk")
    facts = [
        f"Level: {risk.get('level') or 'Low'}", f"Score: {risk.get('score', _NOT_RECORDED)}, the sum over all findings (critical 10, high 5, medium 2, low 1)",
        *([f"Critical or high findings: {risk['critical_high_findings']}"] if "critical_high_findings" in risk else []),
        *([f"Areas to look at first: {', '.join(label(m) for m in risk['priority_modules'])}"] if risk.get("priority_modules") else []),
    ]
    return Section("Risk Assessment", items(facts), short="Risk")


def _decisions(result: RunResult) -> Section | None:
    rows = [[text(d.get("timestamp", "")), text(label(d.get("action", ""))), text(d.get("reason", "")), text(d.get("confidence"))] for d in (result.decision_events or [])[-50:]]
    return Section("Decision Summaries (recent)", table(["Time", "Decision", "Reason", "Confidence"], rows, "", wide=(2,)), short="Decisions") if rows else None


def _healing(result: RunResult) -> Section | None:
    """Locators that no longer matched and what was used instead."""
    rows = [
        [text(h.get("timestamp", "")), text(label(h.get("strategy", ""))), f"<code>{text(h.get('original_locator', ''))}</code>", f"<code>{text(h.get('healed_locator') or '—')}</code>", tag("passed" if h.get("success") else "failed", "Worked" if h.get("success") else "Did not work"), text(h.get("confidence") if h.get("confidence") is not None else "—")]
        for h in (result.healing_events or [])[-50:]
    ]
    return Section("Healing Events (recent)", table(["Time", "Strategy", "Original locator", "Used instead", "Outcome", "Confidence"], rows, ""), short="Healing events") if rows else None


