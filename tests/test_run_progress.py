"""What a run reports while it works: true, in order, and in agreement with the stored result."""
from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit

import pytest
from controlled_sites import run_site
from dashboard_server import quick_functional_tests, run_dashboard

from qa_agent.logic.run_control import STAGES, RunControl

# The first website changes while it is tested, so that steps fail and have to be recovered.
WEBSITES = {"autonomous": "unstable", "exploratory": "brochure_clean"}


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    """One run of each kind, both at the same time and watched from start to end, with what was stored of them."""
    with quick_functional_tests(), run_dashboard(tmp_path_factory.mktemp("progress")) as api, run_site(WEBSITES["autonomous"]) as first, run_site(WEBSITES["exploratory"]) as second:
        sites = dict(zip(WEBSITES, (first, second)))
        seen: dict[str, list[dict[str, Any]]] = {mode: [] for mode in sites}
        for mode, site in sites.items():
            body = {"url": site.url, "run_id": mode, "application_name": "Status desk", "workflow_mode": mode, "max_pages": 3}
            assert api.call("POST", "/api/runs/start", body)[0] == 202
        deadline = time.monotonic() + 200
        while open_runs := [mode for mode in sites if not (seen[mode] and seen[mode][-1]["finished"])]:
            assert time.monotonic() < deadline, open_runs
            for mode in open_runs:
                seen[mode].append(api.call("GET", f"/api/runs/{mode}/progress")[1])
            time.sleep(0.05)
        yield {mode: (site, seen[mode], api.call("GET", f"/api/runs/{mode}")[1]) for mode, site in sites.items()}


@pytest.fixture(params=list(WEBSITES))
def followed(request, runs):
    return runs[request.param]


def test_progress_names_what_happens_at_the_moment(followed) -> None:
    site, seen, _ = followed
    working = seen[:-1]
    assert {progress["application_name"] for progress in seen} == {"Status desk"}
    pages = {progress["current_page"] for progress in working if progress["current_page"]}
    assert pages and {urlsplit(page).netloc for page in pages} == {urlsplit(site.url).netloc}
    scenarios = [progress for progress in working if progress["current_scenario"]]
    assert scenarios
    for progress in scenarios:
        current = progress["current_scenario"]
        assert 1 <= current["number"] <= progress["scenarios_total"] and current["name"]
        assert current["id"] in {scenario["id"] for scenario in progress["scenarios"]}
        if step := progress["current_step"]:
            assert 1 <= step["number"] <= step["total"] and step["name"]
    last = seen[-1]
    assert (last["current_page"], last["current_scenario"], last["current_step"], last["activity"]) == ("", None, None, "")


def test_progress_never_goes_back(followed) -> None:
    _, seen, _ = followed
    for field in ("pages_explored", "scenarios_done", "evidence", "recoveries", "elapsed_s"):
        values = [progress[field] for progress in seen]
        assert values == sorted(values), field
    stages = [stage["stage"] for stage in seen[-1]["stages"]]
    assert stages[0] == "queued" and set(stages) <= set(STAGES) and {"exploring", "executing", "reporting"} <= set(stages)
    starts = [stage["started_s"] for stage in seen[-1]["stages"]]
    assert starts == sorted(starts)
    assert sum(stage["duration_s"] for stage in seen[-1]["stages"]) == pytest.approx(seen[-1]["elapsed_s"], abs=0.5)


def test_progress_agrees_with_the_stored_result(followed) -> None:
    _, seen, stored = followed
    last = seen[-1]
    assert last["status"] == stored["status"] == "completed"
    assert last["pages_explored"] == len(stored["pages"])
    record = stored["adaptive_telemetry"].get("site_test")
    if record is None:
        assert last["defects"] == len(stored["findings"])
        reported = {scenario["id"]: scenario["outcome"] for scenario in last["scenarios"] if scenario["outcome"] not in ("pending", "not_run")}
        results = {test["id"]: test["status"] for test in stored["test_cases"]}
        assert reported and all(results[number] == outcome for number, outcome in reported.items())
        return
    assert {s["id"]: s["outcome"] for s in last["scenarios"]} == {s["scenario_id"]: s["outcome"] for s in record["scenarios"]}
    assert set(last["capabilities"]) == set(record["site"]["capabilities"])
    attempts = record["recovery"]["attempts"]
    assert attempts, "this website is made to need recoveries"
    assert [(entry["scenario"], entry["strategy"], entry["outcome"]) for entry in last["recovery_log"]] == [(a["scenario"], a["strategy"], a["outcome"]) for a in attempts]


def test_nothing_is_reported_after_the_end() -> None:
    control = RunControl("r")
    assert control.cancel() and control.is_finished
    control.update("Too late", stage="executing", status="running", pages_explored=9)
    last = control.snapshot()
    assert (last["status"], last["stage"], last["pages_explored"], last["events"]) == ("cancelled", "finished", 0, [])


def test_a_list_of_runs_stays_small() -> None:
    control = RunControl("r", "http://a.test", "autonomous", "Shop")
    control.update("Working", stage="executing", scenarios=[{"id": "S", "name": "n", "category": "c", "outcome": "pending"}], scenarios_total=1)
    control.note_recovery("n", {"strategy": "dynamic_settling", "outcome": "recovered", "analysis": {"what_failed": "Click", "why": "Late", "safe_to_retry": True, "retry_reason": "Read-only"}})
    short, full = control.snapshot(details=False), control.snapshot()
    assert not {"scenarios", "capabilities", "stages", "recovery_log"} & set(short)
    assert short["application_name"] == full["application_name"] == "Shop" and short["scenarios_total"] == 1
    assert full["recovery_log"][0]["analysis"] == {"safe_to_retry": True, "retry_reason": "Read-only"}
    full["scenarios"][0]["outcome"] = "passed"
    assert control.snapshot()["scenarios"][0]["outcome"] == "pending"  # callers get a copy
