"""Reports are self-contained, hold hostile text as text and stay readable in every format."""
from __future__ import annotations

import base64
import csv
import json
import re
import zipfile
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import pytest
from stored_runs import CONFIRMED, SUSPECTED, defect, failed_step, finding, result, scenario, site_test

from qa_agent.core.brand import PRODUCT_NAME
from qa_agent.core.models import RunResult
from qa_agent.exports import report_page
from qa_agent.exports.reporting import write_reports

URL = "http://shop.test/page"
HOSTILE = "<script>alert(1)</script>\"'><img src=x onerror=alert(2)> \x00\x0b\x1f → 売上 😀"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def _run(folder: Path, kind: str, words: str = "Menu does not open") -> RunResult:
    if kind == "exploratory":
        return result("run_x", URL, str(folder), name=words, findings=[finding(1, words, "high", words), finding(2, "Slow page", "low")], tests=("passed", "failed", "blocked", "not_run"), pages=2, score=81)
    scenarios = [scenario(1, words, "failed", URL, words), scenario(2, "Start page loads", "passed", URL), scenario(3, "Order is paid", "blocked", URL, "Payments are never carried out")]
    scenarios[0].recovery_attempts = [failed_step("rejected", words)]
    record = site_test(URL, [defect(1, words, "high", CONFIRMED, URL), defect(2, "Price looks wrong", "medium", SUSPECTED, URL)], scenarios)
    return result("run_a", URL, str(folder), mode="autonomous", name=words, findings=[finding(1, words, "high")], site=record, tests=("passed",), pages=1, score=None)


@pytest.fixture(params=["autonomous", "exploratory"])
def kind(request) -> str:
    return request.param


def test_the_html_report_asks_nothing_from_other_servers(tmp_path, kind: str) -> None:
    page = (write_reports(_run(tmp_path, kind)) / "report.html").read_text(encoding="utf-8")
    addresses = re.findall(r"<(?:img|script|iframe|source|video|audio|embed|object|link)\b[^>]*?\b(?:src|href|data)=['\"]([^'\"]*)", page) + re.findall(r"url\(['\"]?([^'\")]*)", page)
    assert addresses and all(address.startswith(("data:", "evidence/")) for address in addresses), addresses
    assert "@import" not in page and "<script" not in page


def test_text_from_a_website_stays_text(tmp_path, kind: str) -> None:
    page = (write_reports(_run(tmp_path, kind, HOSTILE)) / "report.html").read_text(encoding="utf-8")
    assert "<script" not in page and "<img src=x" not in page
    assert page.count("&lt;script&gt;alert(1)&lt;/script&gt;") >= 3


@pytest.mark.parametrize("address", ["javascript:alert(1)", "data:text/html,<script>1</script>", "file:///etc/passwd", "vbscript:x"])
def test_only_web_addresses_become_links(tmp_path, address: str) -> None:
    run = _run(tmp_path, "autonomous")
    run.request.url = address
    run.adaptive_telemetry["site_test"]["defects"][0]["url"] = address
    page = (write_reports(run) / "report.html").read_text(encoding="utf-8")
    assert not re.search(r"href=['\"](?:javascript|data:text|file|vbscript)", page)


def test_every_format_can_be_read_whatever_a_website_says(tmp_path, kind: str) -> None:
    with patch("qa_agent.exports.reporting.plain_pdf") as plain:
        folder = write_reports(_run(tmp_path, kind, HOSTILE))
    plain.assert_not_called()
    pdf = (folder / "report.pdf").read_bytes()
    assert pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF")
    with zipfile.ZipFile(folder / "findings.xlsx") as workbook:
        assert workbook.testzip() is None
        for name in workbook.namelist():
            ElementTree.fromstring(workbook.read(name))
        assert "&lt;script&gt;" in workbook.read("xl/worksheets/sheet1.xml").decode()
    ElementTree.fromstring((folder / "junit.xml").read_bytes())
    json.loads((folder / "report.json").read_text(encoding="utf-8"))
    for name in ("findings.csv", "test_cases.csv", "functional_tests.csv"):
        with (folder / name).open(encoding="utf-8", newline="") as file:
            rows = list(csv.reader(file))
        assert {len(row) for row in rows} == {len(rows[0])}, name


def test_a_plain_pdf_is_written_when_the_library_fails(tmp_path) -> None:
    with patch("qa_agent.exports.pdf_report.write_pdf", side_effect=RuntimeError("no fonts")):
        pdf = (write_reports(_run(tmp_path, "exploratory")) / "report.pdf").read_bytes()
    assert pdf.startswith(b"%PDF-") and f"{PRODUCT_NAME} test report".encode() in pdf


def test_a_verdict_is_reported_as_it_was_given(tmp_path) -> None:
    page = (write_reports(_run(tmp_path, "autonomous")) / "report.html").read_text(encoding="utf-8")
    defects = page.split("<h2>Defects</h2>", 1)[1].split("<h2>", 1)[0]
    menu, price = defects.index("Menu does not open"), defects.index("Price looks wrong")
    assert "Confirmed defect" in defects[:price] and "Confirmed defect" not in defects[price:]
    assert "Suspected defect" in defects[menu:]
    recovery = page.split("<h2>Recovery Attempts</h2>", 1)[1].split("<h2>", 1)[0]
    assert "Refused for safety" in recovery and "Recovery successful" not in recovery


@pytest.mark.parametrize(("outcomes", "figure"), [
    ([], "none needed"), (["not_attempted"], "none carried out"), (["rejected"], "none carried out"), (["recovered", "did_not_help", "rejected"], "1 of 2"),
])
def test_a_failed_step_that_was_not_repeated_did_need_a_recovery(tmp_path, outcomes: list[str], figure: str) -> None:
    entry = scenario(1, "Menu opens", "failed" if outcomes else "passed", URL)
    entry.recovery_attempts = [failed_step(outcome) for outcome in outcomes]
    page = (write_reports(result("run_a", URL, str(tmp_path), mode="autonomous", site=site_test(URL, [], [entry]), pages=1)) / "report.html").read_text(encoding="utf-8")
    assert f"<strong>{figure}</strong><span>Recoveries</span>" in page


@pytest.mark.parametrize(("mode", "allowed", "expected", "absent"), [
    ("autonomous", False, ["Changes to data: Not allowed for this run", "Payments and deletions: Never carried out by autonomous runs"], ["Allowed for this run by"]),
    ("autonomous", True, ["Changes to data: Allowed for this run by the person who started it", "Payments and deletions: Never carried out"], ["Not allowed for this run"]),
    ("exploratory", True, ["Changes to data: Allowed for this run by the person who started it"], ["Never carried out"]),  # that promise only holds for autonomous runs
])
def test_the_report_says_truly_what_was_allowed(tmp_path, mode: str, allowed: bool, expected: list[str], absent: list[str]) -> None:
    run = _run(tmp_path, mode)
    run.request.allow_mutations = allowed
    section = (write_reports(run) / "report.html").read_text(encoding="utf-8").split("<h2>Safety and Compliance Verification</h2>", 1)[1].split("</section>", 1)[0]
    for sentence in expected:
        assert sentence in section, sentence
    for sentence in absent:
        assert sentence not in section, sentence


# ----------------------------------------------------------------------
# One file to pass on
# ----------------------------------------------------------------------

@pytest.fixture
def folder(tmp_path) -> Path:
    run = tmp_path / "run"
    (run / "evidence").mkdir(parents=True)
    (run / "evidence" / "home page.png").write_bytes(PNG)
    (run / "evidence" / "notes.txt").write_text("private notes", encoding="utf-8")
    (tmp_path / "secret.png").write_bytes(PNG + b"secret")
    (run / "own.png").write_bytes(PNG + b"own")
    return run


def test_a_saved_report_contains_its_pictures(folder: Path) -> None:
    page = "<a href='evidence/home page.png'><img src='evidence/home page.png' alt='Start page'></a><a href='#evidence'>Evidence</a><a href='https://a.test/evidence/x'>a.test</a>"
    saved = report_page.in_one_file(page, folder)
    picture = f"data:image/png;base64,{base64.b64encode(PNG).decode()}"
    assert saved == f"<a><img src='{picture}' alt='Start page'></a><a href='#evidence'>Evidence</a><a href='https://a.test/evidence/x'>a.test</a>"


@pytest.mark.parametrize("path", ["evidence/../../secret.png", "evidence/../own.png", "evidence/notes.txt", "evidence/missing.png", "evidence/", "evidence/..&#x2F;..&#x2F;secret.png"])
def test_nothing_but_pictures_of_the_run_is_put_into_a_saved_report(folder: Path, path: str) -> None:
    assert report_page.in_one_file(f"<img src='{path}' alt='Start page'>", folder) == "<img alt='Start page'>"


def test_a_saved_report_has_a_largest_size(folder: Path) -> None:
    page = "<img src='evidence/home page.png' alt='1'><img src='evidence/home page.png' alt='2'>"
    with patch.object(report_page, "_MAX_PICTURE_BYTES", len(PNG) + 1):
        saved = report_page.in_one_file(page, folder)
    assert saved.count("data:image/png") == 1 and "<img alt='2'>" in saved
