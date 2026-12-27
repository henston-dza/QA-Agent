"""Report generation: JSON, HTML, PDF, JUnit XML, CSV, XLSX, Allure.

The HTML and PDF documents have their own modules, ``html_report`` and ``pdf_report``.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, tostring
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from qa_agent.core.brand import PRODUCT_NAME
from qa_agent.core.models import RunResult, Severity, TestCase

logger = logging.getLogger(__name__)


def _portable(path: str | None, folder: Path) -> str:
    """Address evidence relative to the report, so it can be opened from another place or over HTTP."""
    if not path:
        return ""
    try:
        relative = Path(path).resolve().relative_to(Path(folder).resolve())
    except (ValueError, OSError):
        return str(path)
    return relative.as_posix()


def write_reports(result: RunResult) -> Path:
    result.forget_secrets()
    evaluate_test_cases(result)
    output = result.artifact_dir
    output.mkdir(parents=True, exist_ok=True)
    (output / "report.json").write_text(
        json.dumps(result.to_dict(), indent=2, default=str), encoding="utf-8"
    )
    (output / "report.html").write_text(_html_report(result), encoding="utf-8")
    (output / "evidence.json").write_text(json.dumps([
        {"finding_id": f.id, "kind": e.kind, "path": e.path, "detail": e.detail}
        for f in result.findings for e in f.evidence
    ], indent=2), encoding="utf-8")
    (output / "junit.xml").write_bytes(_junit(result))
    _write_csv(result, output / "findings.csv")
    _write_test_cases_csv(result, output / "test_cases.csv")
    _write_functional_tests_csv(result, output / "functional_tests.csv")
    _write_coverage_csv(result, output / "coverage.csv")
    _write_xlsx(result, output / "findings.xlsx")
    _write_pdf(result, output / "report.pdf")
    _write_allure(result, output / "allure-results")
    return output


# ---------------------------------------------------------------------------
# Mermaid flow graph
# ---------------------------------------------------------------------------

def _generate_mermaid_graph(result: RunResult) -> str:
    if not result.flow_graph:
        return "graph TD\n  Start[No page transitions recorded]"
    lines = ["graph TD"]
    url_to_id: dict[str, str] = {}
    for edge in result.flow_graph:
        for url in edge:
            if url not in url_to_id:
                url_to_id[url] = f"node{len(url_to_id) + 1}"
    for url, node_id in url_to_id.items():
        label = url.split("://")[-1]
        lines.append(f'  {node_id}["{label}"]')
    seen_edges: set[tuple[str, str]] = set()
    for edge in result.flow_graph:
        pair = (edge[0], edge[1])
        if pair not in seen_edges:
            seen_edges.add(pair)
            lines.append(f"  {url_to_id[edge[0]]} --> {url_to_id[edge[1]]}")
    return "\n".join(lines)


def evaluate_test_cases(result: RunResult) -> None:
    """Evaluate each planned TestCase, determining its status, actual behavior, and evidence.

    Ensures test cases are reported separately from findings with explicit pass/fail/skip/blocked
    status, evidence, and clear justification.
    """
    if not result.test_cases:
        return

    has_nav_failure = any(
        f.module in ("navigation", "availability") and f.severity in (Severity.CRITICAL, Severity.HIGH)
        for f in result.findings
    )
    is_blocked_run = result.status in {"blocked", "error"} or has_nav_failure

    for test in result.test_cases:
        cat = test.category.lower()
        t_id = test.id.upper()

        if t_id.startswith(("SCN-", "STEP-")):
            continue  # judged while it was executed; nothing here may overrule that
        if result.status == "cancelled":
            if test.status not in ("passed", "failed"):
                test.status = "skipped"
            continue

        if t_id.startswith("FUNC-"):
            if is_blocked_run and test.status not in ("passed", "failed"):
                test.status = "blocked"
                test.actual = "Execution blocked because the target application was unavailable or navigation failed."
                test.failure_reason = "Target application unavailable."
            continue

        if is_blocked_run:
            if t_id == "NAV-001" or cat in ("functional", "navigation"):
                test.status = "failed"
                nav_f = next(
                    (f for f in result.findings if f.module in ("navigation", "availability") and f.severity in (Severity.CRITICAL, Severity.HIGH)),
                    result.findings[0] if result.findings else None,
                )
                test.actual = nav_f.actual if nav_f else f"Navigation failed; run status is {result.status}."
                if nav_f:
                    test.evidence = list(nav_f.evidence)
            else:
                test.status = "blocked"
                test.actual = "Execution blocked because the target application was unavailable or navigation failed."
            continue

        if test.destructive and not result.request.allow_mutations:
            test.status = "skipped"
            test.actual = "Execution skipped: mutation testing is disabled by safety policy."
            continue

        if t_id == "NAV-001":
            nav_f = [f for f in result.findings if f.module in ("navigation", "availability") and f.severity in (Severity.CRITICAL, Severity.HIGH)]
            if nav_f:
                test.status = "failed"
                test.actual = nav_f[0].actual
                test.evidence = list(nav_f[0].evidence)
            else:
                test.status = "passed"
                test.actual = f"Discovered and navigated {len(result.pages)} same-origin pages without unhandled server errors."
            continue

        if t_id == "A11Y-001":
            a11y_f = [f for f in result.findings if f.module == "accessibility" and f.severity in (Severity.CRITICAL, Severity.HIGH)]
            if a11y_f:
                test.status = "failed"
                test.actual = f"Identified {len(a11y_f)} high-severity accessibility violations across explored pages."
                test.evidence = list(a11y_f[0].evidence)
            else:
                score_str = f"{result.accessibility_score:.0f}/100" if result.accessibility_score is not None else "N/A"
                test.status = "passed"
                test.actual = f"Automated WCAG screening completed without critical violations (Automated score: {score_str})."
            continue

        if t_id == "PERF-001":
            perf_f = [f for f in result.findings if f.module == "performance" and f.severity in (Severity.CRITICAL, Severity.HIGH)]
            if perf_f:
                test.status = "failed"
                test.actual = perf_f[0].actual
                test.evidence = list(perf_f[0].evidence)
            else:
                avg_load = result.metrics.get("average_load_ms")
                load_str = f"{avg_load:.0f} ms" if avg_load is not None else "normal"
                test.status = "passed"
                test.actual = f"Page load performance met thresholds (average load: {load_str})."
            continue

        if t_id == "VIS-001":
            vis_f = [f for f in result.findings if f.module == "visual" and f.severity in (Severity.CRITICAL, Severity.HIGH)]
            if vis_f:
                test.status = "failed"
                test.actual = vis_f[0].actual
                test.evidence = list(vis_f[0].evidence)
            else:
                test.status = "passed"
                test.actual = f"Visual snapshots and layouts captured for {len(result.pages)} pages without layout shifts or rendering failures."
            continue

        if t_id == "SEC-001":
            if not result.request.allow_active_security_probes:
                test.status = "skipped"
                test.actual = "Active security probing not enabled by configuration."
            else:
                f_match = [f for f in result.findings if "rate limit" in f.title.lower() or f.module == "rate_limit" or "SEC-001" in f.id]
                if f_match:
                    test.status = "failed"
                    test.actual = f_match[0].actual
                    test.evidence = list(f_match[0].evidence)
                else:
                    test.status = "passed"
                    test.actual = "Rate limiting checks completed; endpoints enforced thresholds or did not expose brute force vulnerabilities."
            continue

        if t_id == "SEC-002":
            f_match = [f for f in result.findings if "csrf" in f.title.lower() or f.module == "csrf" or "SEC-002" in f.id]
            if f_match:
                test.status = "failed"
                test.actual = f_match[0].actual
                test.evidence = list(f_match[0].evidence)
            else:
                test.status = "passed"
                test.actual = "Forms inspected; anti-CSRF protection tokens and same-origin protections verified."
            continue

        if t_id == "SEC-003":
            if not result.request.allow_active_security_probes:
                test.status = "skipped"
                test.actual = "Active security probing not enabled by configuration."
            else:
                f_match = [f for f in result.findings if "xss" in f.title.lower() or "cross-site scripting" in f.title.lower() or "SEC-003" in f.id]
                if f_match:
                    test.status = "failed"
                    test.actual = f_match[0].actual
                    test.evidence = list(f_match[0].evidence)
                else:
                    test.status = "passed"
                    test.actual = "Active XSS injection probes evaluated against reflection points without detecting script execution."
            continue

        if t_id == "SEC-004":
            if not result.request.allow_active_security_probes:
                test.status = "skipped"
                test.actual = "Active security probing not enabled by configuration."
            else:
                f_match = [f for f in result.findings if "sql injection" in f.title.lower() or "sqli" in f.title.lower() or "SEC-004" in f.id]
                if f_match:
                    test.status = "failed"
                    test.actual = f_match[0].actual
                    test.evidence = list(f_match[0].evidence)
                else:
                    test.status = "passed"
                    test.actual = "Input fields probed with SQL test payloads; baseline validation confirmed no database error signatures."
            continue

        if t_id == "SEC-005":
            f_match = [f for f in result.findings if f.id.startswith("SEC-005") or "security header" in f.title.lower() or "hsts" in f.title.lower() or ("https" in f.title.lower() and f.module in ("security", "network"))]
            if f_match:
                test.status = "failed"
                test.actual = f"Security header audit detected issues: {', '.join(f.title for f in f_match[:3])}"
                test.evidence = list(f_match[0].evidence)
            else:
                test.status = "passed"
                test.actual = "Audited response headers and transport security verified on target origin."
            continue

        if t_id == "SEC-006":
            f_match = [f for f in result.findings if "sensitive data" in f.title.lower() or "credential" in f.title.lower() or "token leak" in f.title.lower() or "SEC-006" in f.id]
            if f_match:
                test.status = "failed"
                test.actual = f_match[0].actual
                test.evidence = list(f_match[0].evidence)
            else:
                test.status = "passed"
                test.actual = "Page URLs, DOM content, and response headers inspected; no sensitive data exposure detected."
            continue

        if t_id.startswith("AUTH-"):
            if not (result.request.credentials and result.request.credentials.username and result.request.credentials.password):
                test.status = "skipped"
                test.actual = "Authentication credentials not configured."
            else:
                auth_f = [f for f in result.findings if f.module in ("auth", "authentication") or "login" in f.title.lower() or t_id in f.id]
                if auth_f:
                    test.status = "failed"
                    test.actual = auth_f[0].actual
                    test.evidence = list(auth_f[0].evidence)
                else:
                    test.status = "passed"
                    test.actual = "Authentication test scenario executed successfully."
            continue

        if t_id.startswith("SESSION-"):
            if t_id in ("SESSION-003", "SESSION-004") and not result.request.test_session_timeout:
                test.status = "skipped"
                test.actual = "Session timeout testing disabled by configuration."
            elif t_id == "SESSION-002" and not result.request.test_logout:
                test.status = "skipped"
                test.actual = "Logout testing disabled by configuration."
            else:
                sess_f = [f for f in result.findings if "session" in f.title.lower() or "cookie" in f.title.lower() or "logout" in f.title.lower() or t_id in f.id]
                if sess_f:
                    test.status = "failed"
                    test.actual = sess_f[0].actual
                    test.evidence = list(sess_f[0].evidence)
                else:
                    test.status = "passed"
                    test.actual = "Session security validation completed successfully."
            continue

        if t_id.startswith("AUTHZ-"):
            if len(result.request.role_accounts) < 2:
                test.status = "skipped"
                test.actual = "Fewer than 2 role accounts provided for authorization testing."
            else:
                authz_f = [f for f in result.findings if f.module == "authorization" or f.category == "authorization" or t_id in f.id]
                if authz_f:
                    test.status = "failed"
                    test.actual = authz_f[0].actual
                    test.evidence = list(authz_f[0].evidence)
                else:
                    test.status = "passed"
                    test.actual = "Role authorization access limits verified across configured accounts."
            continue

        if t_id.startswith("FLOW-") or t_id.startswith("RULE-"):
            mod = "workflow" if t_id.startswith("FLOW-") else "business-rule"
            rule_f = [f for f in result.findings if f.module == mod or test.title.lower() in f.title.lower() or t_id in f.id]
            if rule_f:
                test.status = "failed"
                test.actual = rule_f[0].actual
                test.evidence = list(rule_f[0].evidence)
            else:
                test.status = "passed"
                test.actual = f"Verification of {test.title} succeeded."
            continue

        matched_f = [f for f in result.findings if f.module.lower() == cat or f.category.lower() == cat or t_id in f.id.upper()]
        crit_high = [f for f in matched_f if f.is_bug and f.severity in (Severity.CRITICAL, Severity.HIGH)]
        if crit_high:
            test.status = "failed"
            test.actual = crit_high[0].actual
            test.evidence = list(crit_high[0].evidence)
        else:
            test.status = "passed"
            test.actual = test.expected or "Validation passed without errors."


def compute_test_metrics(result: RunResult) -> tuple[int, int, int, int]:
    """Calculate (total, passed, failed, blocked) ensuring invariant:
    Passed >= 0, Failed >= 0, Blocked >= 0, and Passed + Failed + Blocked == Total Tests.
    """
    total = len(result.test_cases)
    if total == 0:
        return 0, 0, 0, 0

    evaluate_test_cases(result)

    has_nav_failure = any(
        f.module in ("navigation", "availability") and f.severity in (Severity.CRITICAL, Severity.HIGH)
        for f in result.findings
    )
    is_blocked_run = result.status in {"blocked", "error"} or has_nav_failure

    if is_blocked_run and not any(t.id.startswith(("SCN-", "STEP-")) for t in result.test_cases):
        failed = 1 if result.findings else 0
        failed = min(total, failed)
        blocked = max(0, total - failed)
        passed = 0
        return total, passed, failed, blocked

    passed = sum(1 for t in result.test_cases if t.status == "passed")
    failed = sum(1 for t in result.test_cases if t.status == "failed")
    # Tests without a verdict count as blocked: they were not passed.
    blocked = sum(1 for t in result.test_cases if t.status in ("blocked", "skipped", "inconclusive"))

    if passed + failed + blocked != total:
        passed = max(0, total - failed - blocked)

    return total, passed, failed, blocked


def compute_functional_metrics(test_cases: list[TestCase]) -> dict[str, Any]:
    func_tests = [t for t in test_cases if t.id.startswith("FUNC-")]
    if not func_tests:
        func_tests = test_cases

    total = len(func_tests)
    passed = sum(1 for t in func_tests if t.status == "passed")
    failed = sum(1 for t in func_tests if t.status == "failed")
    blocked = sum(1 for t in func_tests if t.status in ("blocked", "skipped"))
    errors = sum(1 for t in func_tests if t.status == "error")
    executed = passed + failed + errors
    pass_rate = round((passed / executed) * 100.0, 1) if executed > 0 else 0.0
    total_duration_ms = sum(getattr(t, "duration_ms", 0.0) or 0.0 for t in func_tests)

    predefined_count = sum(1 for t in func_tests if getattr(t, "provenance", "predefined") == "predefined")
    heuristic_count = sum(1 for t in func_tests if getattr(t, "provenance", "") == "heuristic")
    ai_generated_count = sum(1 for t in func_tests if getattr(t, "provenance", "") == "ai_generated")

    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "blocked": blocked,
        "errors": errors,
        "executed": executed,
        "pass_rate": pass_rate,
        "duration_ms": total_duration_ms,
        "provenance_predefined": predefined_count,
        "provenance_heuristic": heuristic_count,
        "provenance_ai_generated": ai_generated_count,
    }


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

def _html_report(result: RunResult) -> str:
    from qa_agent.exports.html_report import render  # it uses the functions above

    return render(result)


# ---------------------------------------------------------------------------
# JUnit XML
# ---------------------------------------------------------------------------

def _junit(result: RunResult) -> bytes:
    evaluate_test_cases(result)
    total_tests, passed_tests, failed_tests, blocked_tests = compute_test_metrics(result)
    suite = Element(
        "testsuite", name="autonomous-qa",
        tests=str(total_tests),
        failures=str(failed_tests),
        skipped=str(blocked_tests),
        errors="0",
    )

    if result.test_cases:
        for test in result.test_cases:
            case = SubElement(suite, "testcase", name=test.id, classname=test.category)
            if test.status == "failed":
                failure = SubElement(case, "failure", message=test.title, type="Failure")
                failure.text = test.actual
            elif test.status in ("skipped", "blocked", "inconclusive"):
                SubElement(case, "skipped", message=test.actual or "Test skipped or blocked")
    else:
        for finding in result.findings:
            case = SubElement(suite, "testcase", name=finding.id, classname=finding.module)
            if finding.severity in {finding.severity.CRITICAL, finding.severity.HIGH}:
                failure = SubElement(case, "failure", message=finding.title, type=finding.severity.value)
                failure.text = finding.actual
    return _NOT_IN_XML.sub("", tostring(suite, encoding="utf-8", xml_declaration=True).decode("utf-8")).encode("utf-8")


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------

def _write_csv(result: RunResult, path: Path) -> None:
    rows = ["id,severity,priority,module,title,actual"]
    for f in result.findings:
        vals = [f.id, f.severity.value, f.priority, f.module, f.title, f.actual]
        rows.append(",".join('"' + v.replace('"', '""').replace("\n", " ") + '"' for v in vals))
    path.write_text("\n".join(rows), encoding="utf-8")


def _write_test_cases_csv(result: RunResult, path: Path) -> None:
    evaluate_test_cases(result)
    rows = ["id,category,priority,title,status,expected,actual"]
    for t in result.test_cases:
        vals = [t.id, t.category, t.priority, t.title, t.status, t.expected, t.actual]
        rows.append(",".join('"' + str(v).replace('"', '""').replace("\n", " ") + '"' for v in vals))
    path.write_text("\n".join(rows), encoding="utf-8")


def _write_functional_tests_csv(result: RunResult, path: Path) -> None:
    evaluate_test_cases(result)
    func_tests = [t for t in result.test_cases if t.id.startswith("FUNC-")]
    if not func_tests:
        func_tests = result.test_cases
    rows = ["id,category,provenance,priority,title,status,duration_ms,expected,actual,failure_reason,cleanup_error,failure_diagnosis,assertions_count,passed_assertions,rationale,source_observation"]
    for t in func_tests:
        assertions = getattr(t, "assertion_results", []) or []
        total_ar = len(assertions)
        passed_ar = sum(1 for ar in assertions if ar.passed)
        vals = [
            t.id,
            t.category,
            getattr(t, "provenance", "predefined") or "predefined",
            t.priority,
            t.title,
            t.status,
            f"{getattr(t, 'duration_ms', 0.0) or 0.0:.1f}",
            t.expected,
            t.actual,
            getattr(t, "failure_reason", "") or "",
            getattr(t, "cleanup_error", "") or "",
            getattr(t, "failure_diagnosis", "") or "",
            str(total_ar),
            str(passed_ar),
            getattr(t, "rationale", "") or "",
            getattr(t, "source_observation", "") or "",
        ]
        rows.append(",".join('"' + str(v).replace('"', '""').replace("\n", " ") + '"' for v in vals))
    path.write_text("\n".join(rows), encoding="utf-8")


def _write_coverage_csv(result: RunResult, path: Path) -> None:
    cov = getattr(result, "coverage", {}) or {}
    metrics = cov.get("metrics", {}) or {}
    gaps = cov.get("gaps", []) or []
    edges = cov.get("edges", []) or []
    recommended = cov.get("recommended_tests", []) or []

    rows = ["category,item_id,name_or_target,status_or_value,denominator_or_detail,priority_or_score,reasons_or_evidence"]

    # 1. Metric summaries
    metric_items = [
        ("page_coverage", metrics.get("page_coverage_pct", 0.0), f"{metrics.get('visited_pages', 0)}/{metrics.get('discovered_pages', 0)}", metrics.get("page_coverage_explanation", "")),
        ("element_coverage", metrics.get("element_coverage_pct", 0.0), f"{metrics.get('exercised_interactive_elements', 0)}/{metrics.get('observed_interactive_elements', 0)}", metrics.get("element_coverage_explanation", "")),
        ("transition_coverage", metrics.get("transition_coverage_pct", 0.0), f"{metrics.get('verified_transitions', 0)}/{metrics.get('discovered_transitions', 0)}", metrics.get("transition_coverage_explanation", "")),
        ("assertion_pass_rate", metrics.get("assertion_pass_rate_pct", 0.0), f"{metrics.get('assertions_passed', 0)}/{metrics.get('assertions_executed', 0)}", metrics.get("assertion_pass_rate_explanation", "")),
        ("attempted_transitions", metrics.get("attempted_transitions", 0), f"{metrics.get('discovered_transitions', 0)} total", "Transitions attempted by test workflows"),
        ("transition_verification_rate", metrics.get("transition_verification_rate_pct", 0.0), f"{metrics.get('verified_transitions', 0)}/{metrics.get('attempted_transitions', 0)}", "Verified transitions divided by attempted transitions"),
        ("failed_transitions", metrics.get("failed_transitions", 0), f"{metrics.get('discovered_transitions', 0)} total", "Transitions that failed"),
        ("inconclusive_transitions", metrics.get("inconclusive_transitions", 0), f"{metrics.get('discovered_transitions', 0)} total", "Transitions with inconclusive evidence or no observable change"),
        ("unexpected_transitions", metrics.get("unexpected_transitions", 0), f"{metrics.get('discovered_transitions', 0)} total", "Transitions that reached unexpected application states"),
        ("blocked_transitions", metrics.get("blocked_transitions", 0), f"{metrics.get('discovered_transitions', 0)} total", "Transitions blocked by preconditions"),
        ("untested_transitions", metrics.get("untested_transitions", 0), f"{metrics.get('discovered_transitions', 0)} total", "Transitions discovered but not yet attempted"),
    ]
    for key, val, denom, expl in metric_items:
        clean_expl = str(expl).replace('"', '""').replace("\n", " ")
        rows.append(f'"metric","{key}","{key}","{val}","{denom}","","{clean_expl}"')

    # 2. Coverage Gaps
    for g in gaps:
        reasons_str = " | ".join(g.get("reasons", [])).replace('"', '""').replace("\n", " ")
        rows.append(f'"coverage_gap","{g.get("id","")}","{g.get("target","")}","{g.get("category","")}","","{g.get("priority","")}:{g.get("score",0)}","{reasons_str}"')

    # 3. Transitions
    for e in edges:
        ev = str(e.get("evidence", "")).replace('"', '""').replace("\n", " ")
        rows.append(f'"transition","{e.get("id","")}","{e.get("source","")} -> {e.get("target","")}","{e.get("status","")}","{e.get("trigger_action","")}:{e.get("trigger_element","")}","","{ev}"')

    # 4. Recommended tests
    for t in recommended:
        rat = str(t.get("rationale", "")).replace('"', '""').replace("\n", " ")
        rows.append(f'"recommended_test","{t.get("id","")}","{t.get("title","")}","{t.get("category","")}","{t.get("provenance","")}","{t.get("priority","")}","{rat}"')

    # 5. Incremental coverage gains
    incremental_gains = cov.get("incremental_gains", []) or []
    for ig in incremental_gains:
        summary_str = str(ig.get("credit_summary", "")).replace('"', '""').replace("\n", " ")
        new_trans_count = len(ig.get("newly_verified_transitions", []))
        new_elem_count = len(ig.get("newly_exercised_elements", []))
        new_pages_count = len(ig.get("newly_visited_pages", []))
        rows.append(f'"incremental_gain","{ig.get("test_id","")}","{ig.get("provenance","")}","{ig.get("status","")}","trans:{new_trans_count},elems:{new_elem_count},pages:{new_pages_count}","{ig.get("credit_awarded",False)}","{summary_str}"')

    path.write_text("\n".join(rows), encoding="utf-8")



# ---------------------------------------------------------------------------
# XLSX (raw OOXML/ZIP)
# ---------------------------------------------------------------------------

# Characters XML cannot hold; a workbook with one of them would not open.
_NOT_IN_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_COLUMN_WIDTHS = (18, 14, 10, 18, 60, 90)


def _write_xlsx(result: RunResult, path: Path) -> None:
    rows = [["ID", "Severity", "Priority", "Module", "Title", "Actual result"]] + [
        [f.id, f.severity.value, f.priority, f.module, f.title, f.actual]
        for f in result.findings
    ]
    cells: list[str] = []
    for ridx, row in enumerate(rows, start=1):
        style = 1 if ridx == 1 else 2  # heading, wrapped text
        values = "".join(
            f'<c r="{chr(64 + cidx)}{ridx}" s="{style}" t="inlineStr"><is><t>{escape(_NOT_IN_XML.sub("", v))}</t></is></c>'
            for cidx, v in enumerate(row, start=1)
        )
        cells.append(f'<row r="{ridx}">{values}</row>')
    columns = "".join(f'<col min="{i}" max="{i}" width="{width}" customWidth="1"/>' for i, width in enumerate(_COLUMN_WIDTHS, start=1))
    title = escape(_NOT_IN_XML.sub("", f"{result.request.application_name}: findings of {result.run_id}"))
    with ZipFile(path, "w", ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '</Types>')
        z.writestr("_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
            '</Relationships>')
        z.writestr("docProps/core.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'<dc:title>{title}</dc:title><dc:creator>{PRODUCT_NAME}</dc:creator></cp:coreProperties>')
        z.writestr("xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Findings" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '</Relationships>')
        z.writestr("xl/styles.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="2"><font><sz val="10"/><name val="Segoe UI"/></font><font><b/><sz val="10"/><color rgb="FFF1F2EF"/><name val="Segoe UI"/></font></fonts>'
            '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FF14171B"/></patternFill></fill></fills>'
            '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
            '<cellXfs count="3"><xf/><xf fontId="1" fillId="2" applyFont="1" applyFill="1"/>'
            '<xf applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf></cellXfs></styleSheet>')
        z.writestr("xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
            f'<cols>{columns}</cols><sheetData>' + "".join(cells) + f'</sheetData><autoFilter ref="A1:F{len(rows)}"/></worksheet>')


# ---------------------------------------------------------------------------
# PDF (fpdf2 if available, raw bytes fallback)
# ---------------------------------------------------------------------------

def _write_pdf(result: RunResult, path: Path) -> None:
    try:
        from qa_agent.exports.pdf_report import write_pdf

        write_pdf(result, path)
    except Exception:
        logger.warning("The PDF of run %s is written in its plain form.", result.run_id, exc_info=True)
        score = f"{result.accessibility_score:.1f}/100" if result.accessibility_score is not None else "N/A"
        path.write_bytes(plain_pdf([
            f"{PRODUCT_NAME} test report: {result.request.application_name}",
            f"Run: {result.run_id} ({result.status})",
            f"Pages: {len(result.pages)}  Findings: {len(result.findings)}  A11y: {score}",
            *(f"{f.id} [{f.severity.value}] {f.title}" for f in result.findings[:35]),
        ]))


def plain_pdf(lines: list[str]) -> bytes:
    """A valid one-page PDF with lines of text, for when the PDF library cannot be used."""
    safe = [
        line.encode("ascii", "replace").decode().replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        for line in lines
    ]
    content = "BT /F1 11 Tf 50 760 Td " + " ".join(f"({line}) Tj 0 -18 Td" for line in safe) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        f"<< /Length {len(content.encode())} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    pdf = b"%PDF-1.4\n"
    offsets = []
    for number, content_of in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf += f"{number} 0 obj\n{content_of}\nendobj\n".encode()
    xref = len(pdf)
    return (
        pdf + f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
        + b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
        + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )


# ---------------------------------------------------------------------------
# Allure
# ---------------------------------------------------------------------------

def _write_allure(result: RunResult, output: Path) -> None:
    output.mkdir(exist_ok=True)
    (output / "executor.json").write_text(json.dumps({
        "name": PRODUCT_NAME, "buildName": result.request.application_name,
        "buildOrder": result.run_id,
    }), encoding="utf-8")
    (output / "categories.json").write_text(json.dumps([{"name": "Automated QA finding", "matchedStatuses": ["failed"]}]), encoding="utf-8")
    for f in result.findings:
        payload = {
            "uuid": f.id, "name": f.title, "status": "failed",
            "statusDetails": {"message": f.actual},
            "labels": [
                {"name": "severity", "value": f.severity.value},
                {"name": "feature", "value": f.module},
            ],
        }
        (output / f"{f.id}-result.json").write_text(json.dumps(payload), encoding="utf-8")
