"""Background runs through the real HTTP API and the real dashboard."""
from __future__ import annotations

import json
import os
import time
from typing import Any
from unittest.mock import patch

import pytest
from controlled_sites import run_site
from dashboard_server import DASHBOARD, Api, run_dashboard
from playwright.sync_api import expect, sync_playwright

from qa_agent.exports import background_runs
from qa_agent.exports.scheduler import RunScheduler
from qa_agent.logic.run_control import RunCancelled, RunControl, RunRegistry


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    with run_dashboard(tmp_path_factory.mktemp("api")) as server:
        yield server


@pytest.fixture(scope="module")
def website():
    with run_site("brochure_broken") as site:
        yield site


@pytest.mark.parametrize("mode", ["autonomous", "exploratory"])
def test_a_run_starts_at_once_reports_progress_and_can_be_cancelled(api: Api, website, mode: str) -> None:
    started = time.monotonic()
    status, answer = api.call("POST", "/api/runs/start", {"url": website.url, "run_id": f"cancel_{mode}", "workflow_mode": mode, "db_url": "sqlite:///C:/elsewhere.sqlite"})
    assert status == 202 and time.monotonic() - started < 3
    assert answer["progress_url"] == f"/api/runs/cancel_{mode}/progress"
    assert f"cancel_{mode}" in {r["run_id"] for r in api.call("GET", "/api/active-runs")[1]}
    assert api.call("POST", "/api/runs/start", {"url": website.url, "run_id": f"cancel_{mode}"})[0] == 409
    stages = set()
    while "executing" not in stages:
        progress = api.call("GET", f"/api/runs/cancel_{mode}/progress")[1]
        assert not progress["finished"], progress
        stages.add(progress["stage"])
        time.sleep(0.1)
    assert api.call("POST", f"/api/runs/cancel_{mode}/cancel")[0] == 200
    final = api.wait(f"cancel_{mode}")
    assert final["status"] == "cancelled"
    assert final["pages_explored"] > 0
    assert api.call("POST", f"/api/runs/cancel_{mode}/cancel")[0] == 409
    stored = api.call("GET", f"/api/runs/cancel_{mode}")[1]
    assert stored["status"] == "cancelled"
    assert "elsewhere" not in json.dumps(stored)


@pytest.mark.parametrize(("body", "expected"), [
    ({}, 400), ({"url": "ftp://127.0.0.1/"}, 400), ({"url": "http://169.254.169.254/latest"}, 400), ({"url": "http://metadata.google.internal/"}, 400),
    ({"url": "http://127.0.0.1:1/", "max_pages": 0}, 400), ({"url": "http://127.0.0.1:1/", "timeout_seconds": 999999}, 400), ({"url": "http://127.0.0.1:1/", "run_id": "../../etc"}, 400),
    ({"url": "http://127.0.0.1:1/", "max_pages": "many"}, 400),
])
def test_invalid_requests_are_refused(api: Api, body: dict[str, Any], expected: int) -> None:
    assert api.call("POST", "/api/runs/start", body)[0] == expected


def test_unknown_runs_are_not_found(api: Api) -> None:
    assert api.call("GET", "/api/runs/never_started/progress")[0] == 404
    assert api.call("POST", "/api/runs/never_started/cancel")[0] == 404


def test_the_new_endpoints_need_the_key_when_one_is_set(api: Api) -> None:
    with patch.dict(os.environ, {"QA_API_KEY": "only-for-this-test"}):
        for method, path in (("POST", "/api/runs/start"), ("GET", "/api/active-runs"), ("GET", "/api/runs/x/progress"), ("POST", "/api/runs/x/cancel")):
            body = {"url": "http://127.0.0.1:1/"} if path.endswith("start") else None
            assert api.call(method, path, body)[0] == 401, path
        assert api.call("GET", "/api/active-runs", key="only-for-this-test")[0] == 200


def test_the_queue_is_limited(api: Api, website) -> None:
    waiting = RunRegistry()
    waiting.create("already_waiting")
    with patch.dict(os.environ, {"QA_MAX_QUEUED_RUNS": "1"}), patch.object(background_runs, "registry", waiting):
        assert api.call("POST", "/api/runs/start", {"url": website.url})[0] == 429


def test_an_exploration_ends_after_the_page_it_is_on(api: Api, website) -> None:
    assert api.call("POST", "/api/runs/start", {"url": website.url, "run_id": "explorer", "workflow_mode": "exploratory", "max_pages": 5})[0] == 202
    while (progress := api.call("GET", "/api/runs/explorer/progress")[1])["pages_explored"] < 1:
        assert progress["stage"] in ("queued", "preparing", "exploring"), progress
        time.sleep(0.05)
    assert progress["stage"] == "exploring" and progress["current_page"].startswith(website.url) and progress["evidence"] > 0
    assert api.call("POST", "/api/runs/explorer/cancel")[0] == 200
    final, stored = api.wait("explorer", 30), api.call("GET", "/api/runs/explorer")[1]
    assert final["status"] == stored["status"] == "cancelled"
    assert 1 <= len(stored["pages"]) < 5 and stored["findings"] == []


def test_a_waiting_run_can_be_stopped_before_it_starts(tmp_path, website) -> None:
    with run_dashboard(tmp_path, QA_MAX_CONCURRENT_RUNS="1") as api:
        for name in ("first", "second"):
            assert api.call("POST", "/api/runs/start", {"url": website.url, "run_id": name})[0] == 202
        waiting = api.call("GET", "/api/runs/second/progress")[1]
        assert (waiting["status"], waiting["stage"], waiting["finished"]) == ("queued", "queued", False)
        assert api.call("POST", "/api/runs/second/cancel")[0] == 200
        stopped = api.call("GET", "/api/runs/second/progress")[1]
        assert (stopped["status"], stopped["finished"]) == ("cancelled", True)
        assert [stage["stage"] for stage in stopped["stages"]] == ["queued"]
        assert api.call("POST", "/api/runs/first/cancel")[0] == 200
        assert api.wait("first")["status"] == "cancelled"
        time.sleep(1)  # its place is free now, and it must stay stopped all the same
        assert api.call("GET", "/api/runs/second")[0] == 404
        assert api.call("GET", "/api/runs/second/progress")[1]["status"] == "cancelled"
        assert api.call("GET", "/api/active-runs")[1] == []


def test_schedules_work_before_the_first_run(tmp_path) -> None:
    started: list[dict[str, Any]] = []
    idle, busy = RunScheduler(str(tmp_path / "idle" / "schedules.json")), RunScheduler(str(tmp_path / "busy" / "schedules.json"))
    due = busy.add({"url": "http://a.test/"}, 5) | {"next_run": 0}
    busy._write([due])
    for scheduler in (idle, busy):
        scheduler.start(started.append)
    deadline = time.monotonic() + 10
    while not started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert started == [due["request"]] and idle._thread.is_alive() and busy._thread.is_alive()
    assert busy.list()[0]["next_run"] > time.time()


# ---------------------------------------------------------------------------
# The dashboard
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not DASHBOARD.exists(), reason="the dashboard has not been built")
def test_the_dashboard_starts_a_run_and_shows_its_real_result(api: Api, website) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        tab = browser.new_page()
        tab.route("https://fonts.googleapis.com/**", lambda route: route.fulfill(content_type="text/css", body=""))
        problems: list[str] = []
        tab.on("pageerror", lambda error: problems.append(str(error)))
        tab.on("console", lambda entry: problems.append(entry.text) if entry.type == "error" else None)
        tab.goto(api.base + "/new")
        tab.get_by_label("Application URL").fill(website.url)
        tab.get_by_label("Test priorities").fill("contact")
        tab.get_by_role("button", name="Start test", exact=True).click()
        tab.wait_for_url("**/runs/*")
        run_id = tab.url.rsplit("/", 1)[-1]
        expect(tab.get_by_role("heading", name="Test in progress")).to_be_visible(timeout=15000)
        assert api.call("GET", f"/api/runs/{run_id}/progress")[1]["workflow_mode"] == "autonomous"
        expect(tab.locator(".lifecycle [aria-current=step]")).to_have_count(1)
        expect(tab.get_by_role("heading", name="What was covered")).to_be_visible(timeout=90000)

        stored = api.call("GET", f"/api/runs/{run_id}")[1]["adaptive_telemetry"]["site_test"]
        expect(tab.get_by_text(stored["summary"])).to_be_visible()
        tab.get_by_role("tab", name=f"Pages & Capabilities {len(stored['site']['pages'])}").click()
        expect(tab.get_by_role("heading", name="Capabilities")).to_be_visible()
        tab.get_by_role("tab", name=f"Scenarios {len(stored['scenarios'])}").click()
        for scenario in stored["scenarios"]:
            expect(tab.locator(".entry-title").get_by_text(scenario["name"], exact=True).first).to_be_visible()
        tab.get_by_role("tab", name=f"Defects {len(stored['defects'])}").click()
        for defect in stored["defects"]:
            expect(tab.locator(".entry-title", has_text=defect["title"]).first).to_be_visible()
        words = {"confirmed_defect": "Confirmed defect", "suspected_defect": "Suspected defect"}
        shown = tab.locator("details.entry").evaluate_all("entries => entries.map(e => [e.id, e.innerText])")
        verdicts = {f"defect-{defect['defect_id']}": words[defect["classification"]] for defect in stored["defects"]}
        assert {number: next(word for word in words.values() if word.lower() in text.lower()) for number, text in shown} == verdicts
        tab.locator("details.entry").first.click()
        image = tab.locator("details.entry").first.get_by_role("img")
        expect(image.first).to_be_visible()
        assert image.first.evaluate("(i) => i.decode().then(() => i.naturalWidth)") > 0
        tab.get_by_role("tab", name="Recovery").click()
        expect(tab.get_by_role("heading", name="Recovery strategies")).to_be_visible()
        assert problems == []
        browser.close()


# ---------------------------------------------------------------------------
# Progress and cancellation
# ---------------------------------------------------------------------------

def test_a_checkpoint_stops_a_cancelled_run() -> None:
    control = RunControl("r")
    control.checkpoint("first", stage="exploring")
    assert control.cancel()
    with pytest.raises(RunCancelled):
        control.checkpoint("second")
    assert control.snapshot()["stage"] == "exploring"
    control.finish("cancelled")
    assert not control.cancel()


def test_finished_runs_are_forgotten_but_active_ones_are_kept() -> None:
    runs = RunRegistry()
    active = runs.create("active")
    for i in range(80):
        runs.create(f"done_{i}").finish("completed")
    assert runs.active() == [active]
    assert runs.get("done_0") is None
    assert runs.get("done_79") is not None
    with pytest.raises(ValueError):
        runs.create("active")
