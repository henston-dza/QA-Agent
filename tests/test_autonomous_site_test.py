"""The autonomous mode from the address to the stored report, on controlled websites."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
from controlled_sites import PORTAL_USER, Manifest, Response, RunningSite, Site, page, run_site

from qa_agent.core.database import get_run_findings, get_run_record
from qa_agent.core.models import Credentials, RunRequest
from qa_agent.logic.autonomous_service import execute_autonomous_run
from qa_agent.logic.run_control import RunControl


def run(folder: Path, url: str, control: RunControl | None = None, **options):
    request = RunRequest(url=url, db_url=f"sqlite:///{(folder / 'runs.sqlite').as_posix()}", workflow_mode="autonomous", **options)
    return execute_autonomous_run(request, output_dir=str(folder), control=control)


@pytest.fixture(scope="module")
def broken(tmp_path_factory):
    folder = tmp_path_factory.mktemp("broken")
    with run_site("brochure_broken") as site:
        return run(folder, site.url), site.manifest, folder


@pytest.fixture(scope="module")
def portal(tmp_path_factory):
    folder = tmp_path_factory.mktemp("portal")
    with run_site("portal") as site:
        result = run(folder, site.url, credentials=Credentials(username=PORTAL_USER[0], password=PORTAL_USER[1]), excluded_paths=["/profile"], test_priorities=["records"])
        return result, site, folder


def test_all_planted_defects_and_nothing_else_are_reported(broken) -> None:
    result, manifest, _ = broken
    defects = result.adaptive_telemetry["site_test"]["defects"]
    assert result.status == "completed"
    assert len(defects) == len(manifest.defects)
    for category, text in manifest.defects:
        assert any(d["category"] == category and text in json.dumps(d) and d["classification"] == "confirmed_defect" for d in defects), (category, text)
    assert len(result.findings) == len(defects)


def test_the_report_says_what_was_and_what_was_not_tested(broken) -> None:
    result, _, _ = broken
    report = json.loads((result.artifact_dir / "report.json").read_text(encoding="utf-8"))
    test = report["adaptive_telemetry"]["site_test"]
    assert test["site"]["pages"] and test["site"]["capabilities"] and test["scenarios"] and test["summary"]
    assert sum(test["scenario_counts"].values()) == len(test["scenarios"])
    assert set(test["recovery"]) >= {"attempted", "recovered", "success_rate_pct", "by_strategy", "attempts"}
    assert "discovered" in report["coverage"]["metrics"]["disclaimer"]
    assert all(entry["item"] and entry["reason"] for entry in report["coverage"]["not_tested"])
    html = (result.artifact_dir / "report.html").read_text(encoding="utf-8")
    for heading in ("Defects", "Scenarios", "Pages", "Capabilities", "Recovery Attempts", "Not Tested"):
        assert f"<h2>{heading}</h2>" in html
    for case in result.test_cases:
        assert case.status in ("passed", "failed", "blocked", "inconclusive", "skipped")


def test_screenshots_named_in_the_report_exist(broken) -> None:
    result, _, _ = broken
    test = result.adaptive_telemetry["site_test"]
    shots = [p["screenshot"] for p in test["site"]["pages"]] + [d["screenshot"] for d in test["defects"] if d["screenshot"]]
    assert shots
    assert all(Path(s).is_file() for s in shots)


def test_the_run_is_stored_with_its_details(broken) -> None:
    result, _, folder = broken
    url = f"sqlite:///{(folder / 'runs.sqlite').as_posix()}"
    record = get_run_record(result.run_id, url)
    assert record["status"] == "completed"
    assert json.loads(record["adaptive_telemetry_json"])["site_test"]["summary"] == result.adaptive_telemetry["site_test"]["summary"]
    assert len(get_run_findings(result.run_id, url)) == len(result.findings)


def test_what_lies_behind_the_sign_in_is_tested(portal) -> None:
    result, site, _ = portal
    test = result.adaptive_telemetry["site_test"]
    assert test["sign_in"] == "succeeded"
    assert any(p["requires_auth"] for p in test["site"]["pages"])
    assert test["defects"] == []
    assert not site.forbidden_requests()


def test_the_testers_restrictions_are_respected(portal) -> None:
    result, site, _ = portal
    assert not [path for _, path in site.requests if path.startswith("/profile")]
    assert any(e["reason"] == "excluded by the tester" for e in result.coverage["not_tested"])
    assert any(n.startswith('Focus "records"') for n in result.notes)


def test_credentials_are_nowhere_in_the_results(portal) -> None:
    result, _, folder = portal
    secret = PORTAL_USER[1].encode()
    files = [p for p in folder.rglob("*") if p.is_file()]
    assert any(p.suffix == ".json" for p in files)
    assert not [p.name for p in files if secret in p.read_bytes()]
    with closing(sqlite3.connect(folder / "runs.sqlite")) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert secret not in (folder / "runs.sqlite").read_bytes()


def test_cancelling_keeps_what_was_done_and_stops_the_rest(tmp_path: Path) -> None:
    control = RunControl("cancelled-run")
    with run_site("brochure_clean") as site:
        def cancel_after_two_scenarios() -> None:
            while control.snapshot()["scenarios_done"] < 2 and not control.is_finished:
                time.sleep(0.05)
            control.cancel()

        threading.Thread(target=cancel_after_two_scenarios, daemon=True).start()
        result = run(tmp_path, site.url, control)
        requests = len(site.requests)
        time.sleep(0.3)
        assert len(site.requests) == requests
    counts = result.adaptive_telemetry["site_test"]["scenario_counts"]
    assert result.status == "cancelled"
    assert counts["passed"] >= 2 and counts["not_run"] > 0
    assert (result.artifact_dir / "report.json").is_file()
    assert control.snapshot()["status"] == "cancelled"


def test_an_unreachable_site_is_not_reported_as_tested(tmp_path: Path) -> None:
    with run_site("brochure_clean") as site:
        address = site.url
    result = run(tmp_path, address)
    assert result.status in ("error", "blocked")
    assert not [t for t in result.test_cases if t.status == "passed"]
    assert any("unavailable" in n.lower() for n in result.notes)


def test_the_time_budget_is_respected_and_the_rest_is_named(tmp_path: Path) -> None:
    def slow(req, state):
        time.sleep(1.2)
        return page("Slow", "<h1>Slow</h1>" + "".join(f'<p><a href="/p{i}">Part {i}</a></p>' for i in range(30)), [("/", "Start")])

    with RunningSite(Site("slow", slow, Manifest("slow answers"))) as site:
        started = time.monotonic()
        result = run(tmp_path, site.url, timeout_seconds=30)
        assert time.monotonic() - started < 60
    assert result.adaptive_telemetry["site_test"]["scenario_counts"]["not_run"] > 0
    assert result.coverage["not_tested"]


def test_a_page_that_only_answers_with_an_error_is_not_a_passed_test(tmp_path: Path) -> None:
    with RunningSite(Site("down", lambda req, state: Response("<h1>Service unavailable</h1>", 503), Manifest("down"))) as site:
        result = run(tmp_path, site.url)
    assert result.status != "completed"
    assert not [t for t in result.test_cases if t.status == "passed"]
