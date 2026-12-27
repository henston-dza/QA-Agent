"""The PDF of a run: a short document to read, print and pass on. The HTML report holds every detail."""
from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

from fpdf import FPDF, FontFace

from qa_agent.core import brand
from qa_agent.core.models import RunResult
from qa_agent.exports.html_report import coverage_figures, figures_of, headline, run_duration, run_status
from qa_agent.exports.report_page import Figure, label, tone_of
from qa_agent.exports.site_report import recovery_attempts, site_test_of

_MAX_ROWS = 60
_MARGIN = 16
_INK, _SOFT, _LINE = (20, 23, 26), (95, 104, 114), (214, 219, 221)
_FILL = {"pass": (10, 122, 69), "warn": (180, 126, 14), "fail": (197, 48, 47), "serious": (185, 82, 27), "slate": (124, 133, 143)}
_WORD = {"pass": (5, 107, 54), "warn": (127, 86, 10), "fail": (179, 38, 38), "serious": (150, 62, 16), "slate": _SOFT}
# The fonts every PDF reader has cover Western European text only.
_REPLACED = str.maketrans({"→": "->", "←": "<-", "≥": ">=", "≤": "<=", "\u00a0": " ", "\u202f": " ", "\u2011": "-", "✓": "+", "✗": "x"})


def write_pdf(result: RunResult, path: Path) -> None:
    site = site_test_of(result)
    pdf = _Document(result.request.application_name, f"{result.request.application_name}: test report {result.run_id}")
    _summary(pdf, result, site)
    if site:
        _defects(pdf, site)
        _failed_scenarios(pdf, site)
        _recovery(pdf, site)
        _not_tested(pdf, result)
    else:
        _findings(pdf, result)
        _open_tests(pdf, result)
    if result.notes:
        pdf.heading("Safety Notes")
        for note in result.notes[:20]:
            pdf.paragraph(note, size=9)
    pdf.ln(4)
    pdf.paragraph("The HTML report of this run shows every scenario with its steps, checks, screenshots and evidence.", size=9, color=_SOFT)
    pdf.output(str(path))


def _summary(pdf: _Document, result: RunResult, site: dict[str, Any] | None) -> None:
    lead, results = headline(result, site)
    pdf.paragraph(result.request.application_name, size=22, style="B")
    pdf.ln(1.5)
    pdf.paragraph(run_status(result), size=10, style="B", color=_WORD[tone_of(result.status)])
    pdf.ln(1)
    created = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC").lstrip("0")
    duration = run_duration(result)
    facts = [label(result.workflow_mode), f"Environment: {result.request.environment}", *([f"Duration: {duration}"] if duration else []), f"Created on {created}"]
    pdf.paragraph("    ".join(facts), size=9.5, color=_SOFT)
    pdf.paragraph(f"{result.request.url}    {result.run_id}", size=9.5, color=_SOFT)
    pdf.ln(4)
    pdf.paragraph(lead, size=12)
    pdf.ln(4)
    pdf.pillars(results)
    for group in figures_of(result, site):
        pdf.figures(group)
    if coverage := coverage_figures(result):
        pdf.figures(coverage)


def _defects(pdf: _Document, site: dict[str, Any]) -> None:
    rows = [[d["defect_id"], (label(d["severity"]), tone_of(d["severity"])), (label(d["classification"]), tone_of(d["classification"])), f"{d['title']}\n{d['url']}"] for d in site["defects"]]
    pdf.heading("Defects")
    pdf.table_of(["ID", "Severity", "Verdict", "Defect"], rows, (21, 19, 32, 106), "No defects were observed in what was tested.")


def _failed_scenarios(pdf: _Document, site: dict[str, Any]) -> None:
    rows = [[s["scenario_id"], s["name"], label(s["category"]), _short(s["outcome_reason"])] for s in site["scenarios"] if s["outcome"] == "failed"]
    pdf.heading("Failed Scenarios")
    pdf.table_of(["ID", "Scenario", "Kind", "What was observed"], rows, (31, 56, 26, 65), "No scenario failed.")


def _recovery(pdf: _Document, site: dict[str, Any]) -> None:
    attempts = recovery_attempts(site)
    if attempts:
        pdf.heading("Recovery Attempts")
        pdf.table_of(["Scenario", "Failed step and cause", "Strategy", "Outcome"], [[a["scenario"], f"{a['step']}\n{_short(a['cause'])}", a["strategy"], (a["verdict"], tone_of(a["state"]))] for a in attempts], (52, 60, 32, 34), "")


def _not_tested(pdf: _Document, result: RunResult) -> None:
    gaps = result.coverage.get("not_tested") or []
    pdf.heading("Not Tested")
    pdf.table_of(["Item", "Reason"], [[_short(g["item"]), _short(g["reason"])] for g in gaps], (84, 94), "Everything that was discovered was tested.")


def _findings(pdf: _Document, result: RunResult) -> None:
    pdf.heading("Findings")
    if result.findings:
        pdf.paragraph("Each finding was observed once. Check it before you treat it as a defect.", size=9, color=_SOFT)
    rows = [[f.id, (f.severity.value, tone_of(f.severity.value)), label(f.module), _short(f.title)] for f in result.findings]
    pdf.table_of(["ID", "Severity", "Area", "Finding"], rows, (38, 23, 27, 90), "No findings were recorded.")


def _open_tests(pdf: _Document, result: RunResult) -> None:
    rows = [[t.id, t.title, (label(t.status), tone_of(t.status)), _short(t.failure_reason or t.actual or "")] for t in result.test_cases if t.status != "passed"]
    if result.test_cases:
        pdf.heading("Tests That Did Not Pass")
        pdf.table_of(["ID", "Test", "Status", "Reason"], rows, (36, 50, 20, 72), "Every test passed.")


def _short(words: str) -> str:
    """Messages of the browser run over many lines; the start says what happened."""
    words = " ".join(words.split())
    return words if len(words) <= 220 else words[:217].rstrip() + "..."


class _Document(FPDF):
    """A4 pages with the HINSHO header and footer, and the few building blocks the sections use."""

    def __init__(self, name: str, title: str) -> None:
        super().__init__()
        # WinAnsi, the encoding these fonts are written with: it holds typographic quotes and dashes.
        self.core_fonts_encoding = "cp1252"
        self._name = name
        self.set_title(title)
        self.set_creator(brand.PRODUCT_NAME)
        self.set_margins(_MARGIN, _MARGIN)
        self.c_margin = 0
        self.set_auto_page_break(auto=True, margin=20)
        self.add_page()

    def safe(self, value: Any) -> str:
        return str(value).translate(_REPLACED).encode("cp1252", "replace").decode("cp1252")

    def header(self) -> None:
        first = self.page_no() == 1
        self.image(BytesIO(brand.logo_svg().encode()), x=_MARGIN, y=12, h=7 if first else 4.5)
        self.set_font("Helvetica", "", 9)
        self.set_text_color(*_SOFT)
        self.set_y(13.5 if first else 12)
        self.cell(0, 4.5, "Test report" if first else self.safe(self._name[:70]), align="R")
        line = 23.5 if first else 19.5
        self.set_draw_color(*_LINE)
        self.set_line_width(0.2)
        self.line(_MARGIN, line, self.w - _MARGIN, line)
        self.set_y(line + (9 if first else 6))
        self.set_text_color(*_INK)

    def footer(self) -> None:
        self.set_y(-13)
        self.set_font("Helvetica", "", 8)
        self.set_text_color(*_SOFT)
        self.cell(0, 4, f"Page {self.page_no()} of {{nb}}")
        self.set_x(_MARGIN)
        self.cell(0, 4, self.safe(brand.FULL_NAME), align="R")

    def heading(self, words: str) -> None:
        # Room for the heading and the first row of its table, so they stay together.
        if self.will_page_break(50):
            self.add_page()
        else:
            self.ln(8)
        self.paragraph(words, size=13, style="B")
        self.ln(1.5)

    def paragraph(self, words: str, size: float = 10, style: str = "", color: tuple[int, int, int] = _INK) -> None:
        self.set_font("Helvetica", style, size)
        self.set_text_color(*color)
        self.multi_cell(0, size * 0.48, self.safe(words), new_x="LMARGIN", new_y="NEXT", align="L")
        self.set_text_color(*_INK)

    def pillars(self, results: list[tuple[str, str]]) -> None:
        """One pillar per scenario or test, as in the dashboard, with its legend."""
        if not results:
            return
        width, gap, height = 2.1, 0.9, 8.5
        per_row = int((self.epw + gap) // (width + gap))
        counts: dict[str, int] = {}
        for index, (_, state) in enumerate(results):
            counts[state] = counts.get(state, 0) + 1
            if index and index % per_row == 0:
                self.ln(height + 1.2)
            self._pillar(self.l_margin + (index % per_row) * (width + gap), self.get_y(), width, height, state)
        self.ln(height + 2.5)
        self.set_font("Helvetica", "", 9)
        for state, count in counts.items():
            self._pillar(self.get_x(), self.get_y() + 1, 2.4, 2.4, state)
            words = f"{label(state)} {count}"
            self.set_x(self.get_x() + 4)
            self.cell(self.get_string_width(words) + 6, 4.5, words)
        self.ln(8)

    def _pillar(self, x: float, y: float, width: float, height: float, state: str) -> None:
        # What was not carried out stays an outline.
        carried_out = state not in ("not_run", "skipped", "pending")
        color = _FILL[tone_of(state)] if carried_out else (160, 167, 174)
        with self.local_context(draw_color=color, fill_color=color):
            self.rect(x, y, width, height, style="F" if carried_out else "D")

    def figures(self, figures: list[Figure]) -> None:
        """Figures side by side, in one or two rows."""
        columns = len(figures) if len(figures) <= 6 else (len(figures) + 1) // 2
        width, height = self.epw / columns, 14.5
        rows = -(-len(figures) // columns)
        if self.will_page_break(rows * height + 3):
            self.add_page()
        top = self.get_y()
        self.set_draw_color(*_LINE)
        self.set_line_width(0.2)
        for index in range(len(figures)):
            self.rect(self.l_margin + (index % columns) * width, top + (index // columns) * height, width, height)
        names = [self.safe(" ".join([str(name), *badge])) for _, name, *badge in figures]
        for offset, words, style, size, color in ((2.7, names, "", 7.6, _SOFT), (7, [self.safe(value) for value, *_ in figures], "B", 13, _INK)):
            # All of a row in one size, small enough for the longest.
            self.set_font("Helvetica", style, size)
            while size > 5.5 and max(self.get_string_width(w) for w in words) > width - 5:
                size -= 0.2
                self.set_font("Helvetica", style, size)
            self.set_text_color(*color)
            for index, w in enumerate(words):
                self.set_xy(self.l_margin + (index % columns) * width + 3, top + (index // columns) * height + offset)
                self.cell(width - 5, size * 0.45, w)
        self.set_text_color(*_INK)
        self.set_xy(self.l_margin, top + rows * height + 3)

    def table_of(self, headers: list[str], rows: list[list[Any]], widths: tuple[int, ...], empty: str) -> None:
        """Cells are text or ``(state, tone)``."""
        if not rows:
            self.paragraph(empty, size=10, color=_SOFT)
            return
        self.set_draw_color(*_LINE)
        self.set_line_width(0.2)
        self.set_font("Helvetica", "", 8.5)
        with self.table(
            col_widths=widths, borders_layout="HORIZONTAL_LINES", line_height=4.2, text_align="LEFT", v_align="TOP", padding=(1.4, 2, 1.4, 0),
            headings_style=FontFace(emphasis="BOLD", color=_SOFT), first_row_as_headings=True,
        ) as table:
            head = table.row()
            for name in headers:
                head.cell(self.safe(name))
            for row in rows[:_MAX_ROWS]:
                line = table.row()
                for cell in row:
                    if isinstance(cell, tuple):
                        line.cell(self.safe(cell[0]), style=FontFace(emphasis="BOLD", color=_WORD[cell[1]]))
                    else:
                        line.cell(self.safe(cell))
        if len(rows) > _MAX_ROWS:
            self.ln(1)
            self.paragraph(f"{len(rows) - _MAX_ROWS} more are listed in the HTML report.", size=9, color=_SOFT)
