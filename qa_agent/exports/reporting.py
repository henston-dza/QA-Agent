"""Report generation: HTML dashboard, JSON, JUnit XML, CSV, XLSX, PDF (fpdf2), Allure."""
from __future__ import annotations

import html
import json
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, tostring
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from qa_agent.core.models import RunResult
from qa_agent.testing.audits import classify_wcag_level


def write_reports(result: RunResult) -> Path:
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


def compute_test_metrics(result: RunResult) -> tuple[int, int, int, int]:
    """Calculate (total, passed, failed, blocked) ensuring invariant:
    Passed >= 0, Failed >= 0, Blocked >= 0, and Passed + Failed + Blocked == Total Tests.
    """
    total = len(result.test_cases)
    if total == 0:
        return 0, 0, 0, 0

    has_nav_failure = any(
        f.module == "navigation" and f.severity in {f.severity.CRITICAL, f.severity.HIGH}
        for f in result.findings
    )
    is_blocked_run = result.status in {"blocked", "error"} or has_nav_failure

    if is_blocked_run:
        failed = 1 if result.findings else 0
        failed = min(total, failed)
        blocked = max(0, total - failed)
        passed = 0
        return total, passed, failed, blocked

    failing_modules: set[str] = set()
    for f in result.findings:
        if f.is_bug and f.severity in {f.severity.CRITICAL, f.severity.HIGH}:
            failing_modules.add(f.module.lower())
            if f.category:
                failing_modules.add(f.category.lower())

    failed = 0
    blocked = 0
    passed = 0

    for test in result.test_cases:
        cat = test.category.lower()
        test_id_prefix = test.id.split("-")[0].lower() if "-" in test.id else test.id.lower()

        if test.destructive and not result.request.allow_mutations:
            blocked += 1
        elif (
            cat in failing_modules
            or test_id_prefix in failing_modules
            or (cat == "functional" and ("navigation" in failing_modules or "functional" in failing_modules))
            or (cat == "security" and ("security" in failing_modules or "network" in failing_modules))
            or (cat == "accessibility" and "accessibility" in failing_modules)
            or (cat == "performance" and "performance" in failing_modules)
            or (cat == "visual" and "visual" in failing_modules)
            or (cat == "authorization" and "authorization" in failing_modules)
            or (cat == "workflow" and "workflow" in failing_modules)
            or (cat == "business-rule" and "business-rule" in failing_modules)
        ):
            failed += 1
        else:
            passed += 1

    if passed + failed + blocked != total:
        passed = max(0, total - failed - blocked)

    return total, passed, failed, blocked


# ---------------------------------------------------------------------------
# HTML dashboard
# ---------------------------------------------------------------------------

def _html_report(result: RunResult) -> str:
    a11y_score = result.accessibility_score
    wcag = classify_wcag_level(a11y_score)
    wcag_color = {"AAA": "#22c55e", "AA": "#3b82f6", "A": "#f59e0b", "Needs Work": "#ef4444", "N/A": "#64748b"}.get(wcag, "#64748b")

    rows = "".join(
        f"<tr><td>{html.escape(f.id)}</td>"
        f"<td class='sev-{f.severity.value.lower()}'>{html.escape(f.severity.value)}</td>"
        f"<td>{html.escape(f.module)}</td>"
        f"<td>{html.escape(f.title)}</td>"
        f"<td>{html.escape(f.actual[:120])}</td></tr>"
        for f in result.findings
    ) or "<tr><td colspan='5'>No automated findings.</td></tr>"

    pages_html = "".join(
        f"<li><a href='{html.escape(p.url)}'>{html.escape(p.title or p.url)}</a> "
        f"({p.status or 'no response'}) — {p.browser}"
        + (f" <img src='{html.escape(p.screenshot)}' width='80'>" if p.screenshot else "")
        + (f" <img src='{html.escape(p.dark_screenshot)}' width='80' title='dark mode'>" if p.dark_screenshot else "")
        + "</li>"
        for p in result.pages
    )

    # Executive summary metrics
    critical = sum(1 for f in result.findings if f.severity.value == "Critical")
    high = sum(1 for f in result.findings if f.severity.value == "High")
    medium = sum(1 for f in result.findings if f.severity.value == "Medium")
    low = sum(1 for f in result.findings if f.severity.value == "Low")
    info = sum(1 for f in result.findings if f.severity.value == "Informational")
    risk = result.risk_assessment or {}
    risk_score = risk.get("score", 0)
    ai_summary = getattr(result, "ai_metadata", {}) or {}
    decision_count = len(getattr(result, "decision_events", []) or [])
    healing_count = len(getattr(result, "healing_events", []) or [])
    successful_heals = sum(1 for h in getattr(result, "healing_events", []) if h.get("success") is True)
    rejected_heals = sum(1 for h in getattr(result, "healing_events", []) if h.get("success") is False)

    total_tests, passed_tests, failed_tests, blocked_tests = compute_test_metrics(result)

    mermaid_graph = _generate_mermaid_graph(result)
    metrics = result.metrics
    avg_load = metrics.get("average_load_ms", 0)
    avg_lcp = sum(p.metrics.get("lcp_ms", 0) for p in result.pages) / max(1, len(result.pages))
    avg_tti = sum(p.metrics.get("tti_ms", 0) for p in result.pages) / max(1, len(result.pages))
    evidence_html = "".join(
        f"<details><summary>{html.escape(f.id)} — {html.escape(f.title)}</summary>" +
        "".join(f"<p><b>{html.escape(e.kind)}</b>: {html.escape(e.path or e.detail)}</p>" for e in f.evidence) +
        "</details>" for f in result.findings
    ) or "<p>No evidence attachments.</p>"

    # Decision summaries
    decisions_html = "<p>No decisions recorded.</p>"
    if getattr(result, 'decision_events', None):
        lines = []
        for d in result.decision_events[-50:]:
            lines.append(f"<li>{html.escape(d.get('timestamp', ''))} - {html.escape(d.get('action',''))}: {html.escape(d.get('reason',''))} (confidence={d.get('confidence')})</li>")
        decisions_html = "<ul>" + "".join(lines) + "</ul>"

    # Healing events
    healing_html = "<p>No healing events recorded.</p>"
    if getattr(result, 'healing_events', None):
        lines = []
        for h in result.healing_events[-50:]:
            lines.append(f"<li>{html.escape(h.get('timestamp',''))} - {html.escape(h.get('strategy',''))}: {html.escape(h.get('original_locator',''))} → {html.escape(str(h.get('healed_locator','')))} (success={h.get('success')}, confidence={h.get('confidence')})</li>")
        healing_html = "<ul>" + "".join(lines) + "</ul>"

    return f"""<!doctype html><html lang='en'><head><meta charset='utf-8'>
<title>QA Report {html.escape(result.run_id)}</title>
<link rel='preconnect' href='https://fonts.googleapis.com'>
<link href='https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&display=swap' rel='stylesheet'>
<script type='module'>import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.esm.min.mjs';
mermaid.initialize({{startOnLoad:true}});</script>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}body{{font:15px/1.6 Inter,system-ui;background:#0f172a;color:#e2e8f0;padding:2rem}}
h1{{font-size:1.8rem;font-weight:700;color:#f8fafc;margin-bottom:.25rem}}
h2{{font-size:1.2rem;font-weight:600;color:#94a3b8;margin:2rem 0 .75rem;text-transform:uppercase;letter-spacing:.05em}}
.summary{{display:flex;gap:1rem;flex-wrap:wrap;margin:1.5rem 0}}
.card{{padding:1.2rem 1.5rem;background:#1e293b;border:1px solid #334155;border-radius:.75rem;min-width:10rem}}
.card strong{{display:block;font-size:2rem;font-weight:700;color:#f8fafc}}
.card span{{font-size:.8rem;color:#64748b;text-transform:uppercase;letter-spacing:.05em}}
.badge{{display:inline-block;padding:.25rem .75rem;border-radius:9999px;font-size:.85rem;font-weight:600;background:{wcag_color};color:#fff}}
table{{border-collapse:collapse;width:100%;margin-top:.5rem}}
td,th{{padding:.6rem .9rem;border-bottom:1px solid #1e293b;text-align:left;font-size:.88rem}}
th{{background:#1e293b;color:#94a3b8;font-weight:600;text-transform:uppercase;font-size:.75rem;letter-spacing:.05em}}
tr:hover td{{background:#1e293b}}
.sev-critical{{color:#f87171;font-weight:700}}.sev-high{{color:#fb923c;font-weight:600}}
.sev-medium{{color:#fbbf24}}.sev-low{{color:#34d399}}.sev-informational{{color:#94a3b8}}
pre.mermaid{{background:#1e293b;border:1px solid #334155;border-radius:.75rem;padding:1.5rem;overflow-x:auto;color:#e2e8f0}}
ul{{list-style:none;padding:0}}li{{padding:.4rem 0;border-bottom:1px solid #1e293b;font-size:.9rem}}
a{{color:#60a5fa;text-decoration:none}}a:hover{{text-decoration:underline}}
img{{border-radius:.5rem;margin:.25rem;box-shadow:0 2px 8px rgba(0,0,0,.5)}}
.metrics-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:1rem;margin:.75rem 0}}
</style></head><body>
<h1>🤖 {html.escape(result.request.application_name)}: QA Report</h1>
<p style='color:#64748b'>Run <code style='background:#1e293b;padding:.1rem .4rem;border-radius:.25rem'>{html.escape(result.run_id)}</code>
 — Status: <strong style='color:{"#22c55e" if result.status=="completed" else "#ef4444"}'>{html.escape(result.status)}</strong>
 — Environment: {html.escape(result.request.environment)}</p>

<div class='summary'>
  <div class='card'><strong>{len(result.pages)}</strong><span>Pages explored</span></div>
  <div class='card'><strong>{len(result.test_cases)}</strong><span>Planned checks</span></div>
  <div class='card'><strong>{len(result.findings)}</strong><span>Findings</span></div>
  <div class='card'><strong>{critical}</strong><span>Critical</span></div>
  <div class='card'><strong>{high}</strong><span>High</span></div>
  <div class='card'><strong>{medium}</strong><span>Medium</span></div>
  <div class='card'><strong>{low}</strong><span>Low</span></div>
  <div class='card'><strong>{info}</strong><span>Informational</span></div>
  <div class='card'><strong>{avg_load:.0f} ms</strong><span>Avg page load</span></div>
  <div class='card'><strong>{avg_lcp:.0f} ms</strong><span>Avg LCP</span></div>
  <div class='card'><strong>{avg_tti:.0f} ms</strong><span>Avg TTI</span></div>
  <div class='card'><strong>{f'{result.accessibility_score:.0f}/100' if result.accessibility_score is not None else 'N/A'}</strong><span>A11y score <span class='badge'>{wcag}</span></span></div>
  <div class='card'><strong>{html.escape(str(risk.get('level', 'Low')))}</strong><span>Risk score {html.escape(str(risk_score))}</span></div>
</div>

<h2>Executive Summary</h2>
<div class='metrics-grid'>
  <div class='card'><strong>{total_tests}</strong><span>Total Tests</span></div>
  <div class='card'><strong>{passed_tests}</strong><span>Passed</span></div>
  <div class='card'><strong>{failed_tests}</strong><span>Failed</span></div>
  <div class='card'><strong>{blocked_tests}</strong><span>Blocked</span></div>
  <div class='card'><strong>{len(result.findings)}</strong><span>Total Findings</span></div>
  <div class='card'><strong>{risk_score}</strong><span>Risk Score</span></div>
  <div class='card'><strong>{result.metrics.get('run_duration_s', 0):.1f}s</strong><span>Execution Duration</span></div>
  <div class='card'><strong>{len(result.pages)}</strong><span>Coverage</span></div>
</div>

<h2>AI Summary</h2>
<ul>
  <li>Provider: {html.escape(str(ai_summary.get('provider', 'heuristic')))}</li>
  <li>Model: {html.escape(str(ai_summary.get('model', 'n/a')))}</li>
  <li>Reasoning mode: {html.escape(str(ai_summary.get('reasoning_mode', 'heuristic')))}</li>
  <li>Fallback used: {html.escape(str(ai_summary.get('fallback_used', False)))}</li>
  <li>Autonomous decisions: {decision_count}</li>
  <li>Healing attempts: {healing_count}</li>
  <li>Successful healing: {successful_heals}</li>
  <li>Rejected healing: {rejected_heals}</li>
</ul>

<h2>Risk Summary</h2>
<ul>
  <li>Highest-risk modules: {html.escape(', '.join(sorted({f.module for f in result.findings})[:5]) or 'n/a')}</li>
  <li>Highest-risk workflows: {html.escape(', '.join(sorted({t.id for t in result.test_cases})[:5]) or 'n/a')}</li>
  <li>Security risk: {html.escape(str(risk.get('security_risk', 'low')))}</li>
  <li>Performance risk: {html.escape(str(risk.get('performance_risk', 'low')))}</li>
  <li>Accessibility risk: {html.escape(str(risk.get('accessibility_risk', 'low')))}</li>
  <li>Visual regression risk: {html.escape(str(risk.get('visual_risk', 'low')))}</li>
</ul>

<h2>Findings</h2>
<table><thead><tr><th>ID</th><th>Severity</th><th>Module</th><th>Title</th><th>Actual result</th></tr></thead>
<tbody>{rows}</tbody></table>

<h2>Application Flow Graph</h2>
<pre class='mermaid'>{html.escape(mermaid_graph)}</pre>

<h2>Pages Explored</h2><ul>{pages_html}</ul>

<h2>Safety Notes</h2>
<ul>{''.join(f"<li>• {html.escape(n)}</li>" for n in result.notes)}</ul>

<h2>Regression vs Previous Run</h2>
<p>{json.dumps(result.regression)}</p>
<h2>Risk Assessment</h2>
<p>{html.escape(json.dumps(risk))}</p>
<h2>Evidence</h2>{evidence_html}
<h2>Decision Summaries (recent)</h2>
{decisions_html}
<h2>Healing Events (recent)</h2>
{healing_html}
</body></html>"""


# ---------------------------------------------------------------------------
# JUnit XML
# ---------------------------------------------------------------------------

def _junit(result: RunResult) -> bytes:
    total_tests, passed_tests, failed_tests, blocked_tests = compute_test_metrics(result)
    suite = Element(
        "testsuite", name="autonomous-qa",
        tests=str(total_tests),
        failures=str(failed_tests),
        skipped=str(blocked_tests),
        errors="0",
    )

    failing_by_mod: dict[str, list[Finding]] = {}
    for f in result.findings:
        failing_by_mod.setdefault(f.module.lower(), []).append(f)

    if result.test_cases:
        has_nav_failure = any(
            f.module == "navigation" and f.severity in {f.severity.CRITICAL, f.severity.HIGH}
            for f in result.findings
        )
        is_blocked_run = result.status in {"blocked", "error"} or has_nav_failure

        for test in result.test_cases:
            case = SubElement(suite, "testcase", name=test.id, classname=test.category)
            cat = test.category.lower()
            test_id_prefix = test.id.split("-")[0].lower() if "-" in test.id else test.id.lower()

            if is_blocked_run:
                if (test.id == "NAV-001" or cat in {"functional", "navigation"}) and result.findings:
                    f = result.findings[0]
                    failure = SubElement(case, "failure", message=f.title, type=f.severity.value)
                    failure.text = f.actual
                else:
                    SubElement(case, "skipped", message="Target unavailable or application testing blocked")
            elif test.destructive and not result.request.allow_mutations:
                SubElement(case, "skipped", message="Mutation disabled by safety policy")
            else:
                matched = (
                    failing_by_mod.get(cat, [])
                    or failing_by_mod.get(test_id_prefix, [])
                    or (failing_by_mod.get("navigation", []) if cat == "functional" else [])
                )
                crit_high = [f for f in matched if f.is_bug and f.severity in {f.severity.CRITICAL, f.severity.HIGH}]
                if crit_high:
                    f = crit_high[0]
                    failure = SubElement(case, "failure", message=f.title, type=f.severity.value)
                    failure.text = f.actual
    else:
        for finding in result.findings:
            case = SubElement(suite, "testcase", name=finding.id, classname=finding.module)
            if finding.severity in {finding.severity.CRITICAL, finding.severity.HIGH}:
                failure = SubElement(case, "failure", message=finding.title, type=finding.severity.value)
                failure.text = finding.actual
    return tostring(suite, encoding="utf-8", xml_declaration=True)


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------

def _write_csv(result: RunResult, path: Path) -> None:
    rows = ["id,severity,priority,module,title,actual"]
    for f in result.findings:
        vals = [f.id, f.severity.value, f.priority, f.module, f.title, f.actual]
        rows.append(",".join('"' + v.replace('"', '""').replace("\n", " ") + '"' for v in vals))
    path.write_text("\n".join(rows), encoding="utf-8")


# ---------------------------------------------------------------------------
# XLSX (raw OOXML/ZIP)
# ---------------------------------------------------------------------------

def _write_xlsx(result: RunResult, path: Path) -> None:
    rows = [["ID", "Severity", "Priority", "Module", "Title", "Actual result"]] + [
        [f.id, f.severity.value, f.priority, f.module, f.title, f.actual]
        for f in result.findings
    ]
    cells: list[str] = []
    for ridx, row in enumerate(rows, start=1):
        values = "".join(
            f'<c r="{chr(64 + cidx)}{ridx}" t="inlineStr"><is><t>{escape(v)}</t></is></c>'
            for cidx, v in enumerate(row, start=1)
        )
        cells.append(f'<row r="{ridx}">{values}</row>')
    with ZipFile(path, "w", ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '</Types>')
        z.writestr("_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>')
        z.writestr("xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Findings" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '</Relationships>')
        z.writestr("xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData>' + "".join(cells) + '</sheetData></worksheet>')


# ---------------------------------------------------------------------------
# PDF (fpdf2 if available, raw bytes fallback)
# ---------------------------------------------------------------------------

def _write_pdf(result: RunResult, path: Path) -> None:
    def _pdf_safe(value: object) -> str:
        return str(value).encode("latin-1", "replace").decode("latin-1")

    try:
        from fpdf import FPDF  # type: ignore
        pdf = FPDF()
        pdf.set_auto_page_break(auto=True, margin=15)
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 18)
        pdf.cell(0, 12, _pdf_safe(f"QA Report: {result.request.application_name}"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 11)
        pdf.cell(0, 8, _pdf_safe(f"Run ID: {result.run_id}  |  Status: {result.status}"), new_x="LMARGIN", new_y="NEXT")
        a11y_str = f"{result.accessibility_score:.1f}/100" if result.accessibility_score is not None else "N/A (Blocked)"
        pdf.cell(0, 8, _pdf_safe(f"Pages: {len(result.pages)}  |  Findings: {len(result.findings)}  |  A11y Score: {a11y_str}"), new_x="LMARGIN", new_y="NEXT")
        from qa_agent.testing.audits import classify_wcag_level
        pdf.cell(0, 8, _pdf_safe(f"WCAG Level: {classify_wcag_level(result.accessibility_score)}"), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(4)
        # Summary metrics
        pdf.set_font("Helvetica", "B", 13)
        pdf.cell(0, 9, "Performance Metrics", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 10)
        avg_load = result.metrics.get("average_load_ms", 0)
        avg_lcp = sum(p.metrics.get("lcp_ms", 0) for p in result.pages) / max(1, len(result.pages))
        avg_tti = sum(p.metrics.get("tti_ms", 0) for p in result.pages) / max(1, len(result.pages))
        pdf.cell(0, 7, _pdf_safe(f"Avg Page Load: {avg_load:.0f} ms    Avg LCP: {avg_lcp:.0f} ms    Avg TTI: {avg_tti:.0f} ms"), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(4)
        # Findings table
        pdf.set_font("Helvetica", "B", 13)
        pdf.cell(0, 9, "Findings", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "B", 9)
        for col, w in [("ID", 28), ("Severity", 22), ("Module", 28), ("Title", 0)]:
            pdf.cell(w, 7, col, border=1)
        pdf.ln()
        pdf.set_font("Helvetica", "", 9)
        for f in result.findings[:60]:
            title_trunc = f.title[:55] if len(f.title) > 55 else f.title
            for val, w in [(f.id, 28), (f.severity.value, 22), (f.module, 28), (title_trunc, 0)]:
                pdf.cell(w, 6, _pdf_safe(val), border=1)
            pdf.ln()
        # Notes
        pdf.ln(4)
        pdf.set_font("Helvetica", "B", 13)
        pdf.cell(0, 9, "Safety Notes", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 9)
        for note in result.notes[:20]:
            pdf.multi_cell(0, 6, _pdf_safe(f"- {note}"))
        pdf.output(str(path))
    except Exception:
        # Raw PDF fallback
        lines = (
            [f"QA Report: {result.request.application_name}",
             f"Run: {result.run_id} ({result.status})",
             f"Pages: {len(result.pages)}  Findings: {len(result.findings)}  A11y: {f'{result.accessibility_score:.1f}/100' if result.accessibility_score is not None else 'N/A'}"]
            + [f"{f.id} [{f.severity.value}] {f.title}" for f in result.findings[:35]]
        )
        safe = [
            ln.encode("ascii", "replace").decode()
               .replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            for ln in lines
        ]
        content = "BT /F1 11 Tf 50 760 Td " + " ".join(f"({ln}) Tj 0 -18 Td" for ln in safe) + " ET"
        objects = [
            "<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
            f"<< /Length {len(content.encode())} >>\nstream\n{content}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
        pdf = b"%PDF-1.4\n"
        offsets = [0]
        for i, obj in enumerate(objects, start=1):
            offsets.append(len(pdf))
            pdf += f"{i} 0 obj\n{obj}\nendobj\n".encode()
        xref = len(pdf)
        pdf += (
            f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode()
            + b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets[1:])
            + f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
        )
        path.write_bytes(pdf)


# ---------------------------------------------------------------------------
# Allure
# ---------------------------------------------------------------------------

def _write_allure(result: RunResult, output: Path) -> None:
    output.mkdir(exist_ok=True)
    (output / "executor.json").write_text(json.dumps({
        "name": "Autonomous QA Agent", "buildName": result.request.application_name,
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
