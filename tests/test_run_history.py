"""The stored history through the API: list of runs, totals, defects across runs, comparison and deletion."""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from stored_runs import CONFIRMED, SUSPECTED, defect, finding, result, scenario, site_test

from qa_agent.core import run_queries
from qa_agent.core.database import delete_run, save_run
from qa_agent.exports.history import compare_with_previous
from qa_agent.exports.reporting import write_reports
from qa_agent.exports.server import app

NOW = datetime.now(timezone.utc).replace(microsecond=0)
LINK, PRICE, LOGIN, MENU = "Broken link on Start", "Price {} is not formatted", "Sign-in fails", "Menu does not open"
HISTORY_ENDPOINTS = ("/api/system", "/api/insights", "/api/defects", "/api/runs?limit=5", "/api/runs/shop_3/comparison")


def store(
    run_id: str, url: str, ago: timedelta, *, mode: str = "autonomous", status: str = "completed", defects: list[tuple[str, str, str]] | None = None, findings: tuple[tuple[str, str], ...] = (),
    inconclusive: tuple[str, ...] = (), metrics: dict[str, float] | None = None, coverage: float | None = None, score: float | None = None, tests: tuple[str, ...] = (), pages: int = 0, name: str = "",
) -> None:
    """Save a run the way the engine does, with the time it ended moved into the past."""
    found = [finding(i, title, severity) for i, (title, severity, *_) in enumerate([*(defects or []), *findings])]
    metrics, record = dict(metrics or {}), None
    if defects is not None:
        confirmed = sum(kind == CONFIRMED for *_, kind in defects)
        metrics |= {"confirmed_defects": confirmed, "suspected_defects": len(defects) - confirmed}
        scenarios = [scenario(1, "Visitor opens the start page", "passed", url)] + [scenario(n, title, "inconclusive", f"{url}/search", "No clear answer") for n, title in enumerate(inconclusive, 2)]
        record = site_test(url, [defect(n, *entry, f"{url}/page", "evidence/a.png") for n, entry in enumerate(defects)], scenarios)
    save_run(result(
        run_id, url, os.environ["QA_OUTPUT_DIR"], mode=mode, status=status, name=name, findings=found, site=record, tests=tests, pages=pages, score=score, metrics=metrics,
        coverage={"page_coverage_pct": coverage} if coverage is not None else None,
    ))
    connection = sqlite3.connect(os.environ["QA_AGENT_DB_URL"].removeprefix("sqlite:///"))
    with connection:
        connection.execute("UPDATE runs SET created_at=? WHERE run_id=?", ((NOW - ago).strftime("%Y-%m-%d %H:%M:%S"), run_id))
    connection.close()


@contextmanager
def own_data(folder: Path):
    """The application with its own database and artifacts, never those of the person who runs the tests."""
    environment = {"QA_OUTPUT_DIR": str(folder / "artifacts"), "QA_AGENT_DB_URL": f"sqlite:///{(folder / 'runs.sqlite').as_posix()}", "QA_API_KEY": ""}
    with patch.dict(os.environ, environment), patch("qa_agent.core.database._DEFAULT_DB", folder / "runs.sqlite"), patch.object(run_queries, "_cache", run_queries._VerdictCache()):
        (folder / "artifacts").mkdir()
        yield TestClient(app)


@pytest.fixture
def empty(tmp_path):
    with own_data(tmp_path) as client:
        yield client


@pytest.fixture(scope="module")
def history(tmp_path_factory):
    with own_data(tmp_path_factory.mktemp("history")) as client:
        shop, depot = "http://shop.test", "http://depot.test:8080"
        store("old_1", "http://old.test", timedelta(days=400), findings=(("Image is missing", "low"),))
        store("shop_1", shop, timedelta(days=40), defects=[(LINK, "high", CONFIRMED), (PRICE.format("12.50"), "medium", SUSPECTED)], metrics={"run_duration_s": 60}, coverage=80, pages=4, score=90)
        store(
            "shop_2", shop, timedelta(days=10), defects=[(LINK, "high", CONFIRMED), (PRICE.format("13,75"), "medium", SUSPECTED), (LOGIN, "critical", CONFIRMED)],
            metrics={"run_duration_s": 90, "recoveries_attempted": 3, "recoveries_succeeded": 2}, coverage=90, pages=6, score=80, tests=("passed", "passed", "failed"), name="Shop nightly",
        )
        store("shop_3", shop, timedelta(days=2), defects=[(PRICE.format("14.00"), "medium", SUSPECTED), (MENU, "low", CONFIRMED)], inconclusive=("Search finds nothing",), metrics={"run_duration_s": 30}, coverage=70, pages=5)
        store("shop_4", shop, timedelta(days=1), status="cancelled", defects=[], metrics={"run_duration_s": 5})
        store("depot_1", depot, timedelta(days=5), mode="exploratory", status="failed", findings=(("Slow page", "low"), ("Script error", "high")), score=88, tests=("passed", "blocked"))
        store("depot_2", depot, timedelta(hours=3), mode="exploratory", status="error", metrics={"run_duration_s": 7})
        yield client


def _ids(answer) -> list[str]:
    assert answer.status_code == 200, answer.text
    return [run["run_id"] for run in answer.json()]


# ----------------------------------------------------------------------
# List of runs
# ----------------------------------------------------------------------

NEWEST_FIRST = ["depot_2", "shop_4", "shop_3", "depot_1", "shop_2", "shop_1", "old_1"]


def test_the_list_is_paged_and_says_how_many_runs_there_are(history) -> None:
    first, second = history.get("/api/runs?limit=4"), history.get("/api/runs?limit=4&offset=4")
    assert _ids(first) + _ids(second) == NEWEST_FIRST
    assert first.headers["X-Total-Count"] == second.headers["X-Total-Count"] == "7"
    assert _ids(history.get("/api/runs?limit=4&offset=50")) == []


@pytest.mark.parametrize(("filters", "expected"), [
    ("status=failed,error", ["depot_2", "depot_1"]), ("mode=exploratory", ["depot_2", "depot_1"]), ("site=SHOP.test", ["shop_4", "shop_3", "shop_2", "shop_1"]), ("site=depot.test", []),
    ("q=nightly", ["shop_2"]), ("q=OLD.TEST", ["old_1"]), ("q=shop_1", ["shop_1"]), ("q=%25", []), ("q=nothing%20like%20this", []), ("site=shop.test&status=completed&q=shop_", ["shop_3", "shop_2", "shop_1"]),
])
def test_the_list_can_be_filtered_and_searched(history, filters: str, expected: list[str]) -> None:
    answer = history.get(f"/api/runs?limit=50&{filters}")
    assert _ids(answer) == expected
    assert answer.headers["X-Total-Count"] == str(len(expected))


def test_runs_without_a_value_come_last_in_either_direction(history) -> None:
    assert _ids(history.get("/api/runs?limit=50&sort=duration_s&order=asc")) == ["shop_4", "depot_2", "shop_3", "shop_1", "shop_2", "depot_1", "old_1"]
    assert _ids(history.get("/api/runs?limit=50&sort=duration_s&order=desc")) == ["shop_2", "shop_1", "shop_3", "depot_2", "shop_4", "depot_1", "old_1"]
    assert _ids(history.get("/api/runs?limit=2&sort=findings_count&order=desc"))[0] == "shop_2"
    assert _ids(history.get("/api/runs?limit=50&sort=password")) == NEWEST_FIRST  # an unknown key changes nothing


def test_the_time_a_run_started_differs_from_the_time_it_was_stored(empty) -> None:
    store("long", "http://a.test", timedelta(minutes=1), metrics={"run_duration_s": 7200})
    store("short", "http://a.test", timedelta(minutes=30), metrics={"run_duration_s": 20})
    assert _ids(empty.get("/api/runs?limit=5")) == ["long", "short"]
    assert _ids(empty.get("/api/runs?limit=5&sort=started_at&order=desc")) == ["short", "long"]
    assert _ids(empty.get("/api/runs?limit=5&sort=started_at&order=asc")) == ["long", "short"]


def test_a_row_holds_what_was_recorded_and_nothing_else(history) -> None:
    rows = {run["run_id"]: run for run in history.get("/api/runs?limit=50").json()}
    row = rows["shop_2"]
    assert (row["duration_s"], row["page_coverage_pct"], row["pages_count"], row["accessibility_score"], row["site"]) == (90, 90, 6, 80, "shop.test")
    assert (row["confirmed_defects"], row["suspected_defects"], row["recoveries"]) == (2, 1, {"attempted": 3, "succeeded": 2})
    assert row["tests"] == {"passed": 2, "failed": 1} and row["severities"] == {"high": 1, "medium": 1, "critical": 1}
    old = rows["old_1"]
    assert [old[name] for name in ("duration_s", "started_at", "page_coverage_pct", "confirmed_defects", "suspected_defects", "recoveries", "accessibility_score")] == [None] * 7


def test_the_list_without_a_limit_keeps_its_old_form(history) -> None:
    runs = history.get("/api/runs").json()
    assert [run["run_id"] for run in runs] == NEWEST_FIRST
    assert all("report_available" in run and "tests" not in run for run in runs)


@pytest.mark.parametrize("path", ["/api/runs?limit=0", "/api/runs?limit=201", "/api/runs?limit=5&offset=-1", "/api/insights?days=-1", "/api/insights?days=4000", "/api/defects?limit=0", "/api/defects?offset=-1"])
def test_values_outside_the_limits_are_refused(history, path: str) -> None:
    assert history.get(path).status_code == 422


# ----------------------------------------------------------------------
# Totals and trends
# ----------------------------------------------------------------------

def test_totals_are_the_sum_of_the_stored_runs(history) -> None:
    overview = history.get("/api/insights").json()
    totals = overview["totals"]
    assert (totals["runs"], totals["completed"], totals["failed"], totals["cancelled"], totals["blocked"]) == (7, 4, 2, 1, 0)
    assert (totals["success_rate_pct"], totals["websites"], totals["pages"], totals["findings"]) == (57.1, 3, 15, 10)
    assert (totals["average_duration_s"], totals["average_page_coverage_pct"], totals["runs_with_coverage"]) == (38.4, 80, 3)
    assert (totals["average_accessibility_score"], totals["runs_with_accessibility"]) == (86, 3)
    assert (totals["confirmed_defects"], totals["suspected_defects"], totals["runs_with_verdicts"]) == (4, 3, 4)
    assert totals["recoveries"] == {"attempted": 3, "succeeded": 2}
    assert overview["severities"] == {"critical": 1, "high": 3, "medium": 3, "low": 3, "informational": 0}
    assert overview["previous"] is None and overview["stored_runs"] == 7
    assert [(site["site"], site["runs"], site["last_run_id"], site["last_status"]) for site in overview["websites"]] == [
        ("shop.test", 4, "shop_4", "cancelled"), ("depot.test:8080", 2, "depot_2", "error"), ("old.test", 1, "old_1", "completed"),
    ]


@pytest.mark.parametrize(("days", "unit"), [(7, "day"), (30, "day"), (90, "week"), (365, "month"), (0, "month")])
def test_a_trend_contains_every_run_of_its_period_once(history, days: int, unit: str) -> None:
    overview = history.get(f"/api/insights?days={days}").json()
    points = overview["trend"]["points"]
    assert overview["trend"]["unit"] == unit and len(points) <= 50
    assert [point["start"] for point in points] == sorted({point["start"] for point in points})
    for name in ("completed", "failed", "cancelled", "blocked", "findings"):
        assert sum(point[name] for point in points) == overview["totals"][name], name


def test_a_period_is_compared_with_the_one_before(history) -> None:
    overview = history.get("/api/insights?days=30").json()
    assert (overview["totals"]["runs"], overview["previous"]["runs"], overview["stored_runs"]) == (5, 1, 7)
    assert overview["previous"]["average_duration_s"] == 60


def test_nothing_is_invented_for_an_empty_history(empty) -> None:
    overview = empty.get("/api/insights?days=30").json()
    assert (overview["totals"]["runs"], overview["stored_runs"], overview["previous"], overview["websites"]) == (0, 0, None, [])
    for name in ("success_rate_pct", "average_duration_s", "average_page_coverage_pct", "average_accessibility_score", "confirmed_defects", "suspected_defects", "recoveries"):
        assert overview["totals"][name] is None, name
    assert empty.get("/api/defects").json() == {"total": 0, "counts": {"classification": {}, "severity": {}, "state": {}}, "items": []}
    answer = empty.get("/api/runs?limit=10")
    assert (answer.json(), answer.headers["X-Total-Count"]) == ([], "0")


# ----------------------------------------------------------------------
# Defects across runs
# ----------------------------------------------------------------------

def _defects(client, filters: str = "") -> dict[str, dict[str, Any]]:
    return {item["title"]: item for item in client.get(f"/api/defects?limit=100&{filters}").json()["items"]}


def test_the_same_problem_is_listed_once_with_its_history(history) -> None:
    price = _defects(history, "q=price")[PRICE.format("14.00")]
    assert (price["occurrences"], price["run_id"], price["in_latest_run"]) == (3, "shop_3", True)
    assert (price["first_seen"][:10], price["last_seen"][:10]) == tuple(str((NOW - timedelta(days=d)).date()) for d in (40, 2))
    assert (price["scenario"], price["evidence_count"], price["classification"]) == ("Visitor opens the start page", 2, "suspected_defect")


def test_a_problem_counts_as_gone_when_a_later_complete_run_did_not_find_it(history) -> None:
    # shop_4 was cancelled, so it says nothing about what is still there.
    assert set(_defects(history, "site=shop.test&state=current")) == {PRICE.format("14.00"), MENU, "Search finds nothing"}
    assert set(_defects(history, "site=shop.test&state=gone")) == {LINK, LOGIN}


def test_a_problem_is_not_called_gone_without_a_later_run_that_shows_it(empty) -> None:
    # One website has only a cancelled run. On the other one, a run found something new before it was cancelled.
    store("only_1", "http://only.test", timedelta(days=3), status="cancelled", defects=[(MENU, "medium", CONFIRMED)])
    store("next_1", "http://next.test", timedelta(days=5), defects=[(MENU, "medium", CONFIRMED)])
    store("next_2", "http://next.test", timedelta(days=4), status="cancelled", defects=[(LINK, "low", SUSPECTED)])
    assert set(_defects(empty, "site=only.test&state=current")) == {MENU}
    assert set(_defects(empty, "site=next.test&state=current")) == {MENU, LINK}
    assert _defects(empty, "state=gone") == {}
    store("next_3", "http://next.test", timedelta(days=1), defects=[(LINK, "low", SUSPECTED)])
    assert set(_defects(empty, "state=gone")) == {MENU} and set(_defects(empty, "site=next.test&state=current")) == {LINK}


def test_what_was_not_verified_is_never_called_confirmed(history) -> None:
    kinds = {title: item["classification"] for title, item in _defects(history).items()}
    assert {title for title, kind in kinds.items() if kind == "confirmed_defect"} == {LINK, LOGIN, MENU}
    assert {title for title, kind in kinds.items() if kind == "unclassified"} == {"Slow page", "Script error", "Image is missing"}  # exploratory and older runs
    assert kinds["Search finds nothing"] == "inconclusive"


def test_defects_are_sorted_by_certainty_and_severity_and_counted_for_every_filter(history) -> None:
    answer = history.get("/api/defects?severity=high").json()
    assert [(item["title"], item["severity"]) for item in answer["items"]] == [(LINK, "high"), ("Script error", "high")]
    assert answer["counts"]["severity"] == {"critical": 1, "high": 2, "medium": 1, "low": 3, "none": 1}  # what another choice would show
    assert answer["counts"]["classification"] == {"confirmed_defect": 1, "unclassified": 1}
    everything = history.get("/api/defects").json()
    assert [item["title"] for item in everything["items"]][:3] == [LOGIN, LINK, MENU]
    assert everything["total"] == len(everything["items"]) == 8


# ----------------------------------------------------------------------
# Comparison with the run before
# ----------------------------------------------------------------------

def test_a_run_is_compared_with_the_previous_complete_run_of_the_same_website(history) -> None:
    answer = history.get("/api/runs/shop_3/comparison").json()
    assert answer["previous"]["run_id"] == "shop_2"
    assert [entry["title"] for entry in answer["new"]] == [MENU]
    assert [entry["title"] for entry in answer["persisting"]] == [PRICE.format("14.00")]
    assert {entry["title"] for entry in answer["gone"]} == {LINK, LOGIN}
    for alone in ("shop_1", "shop_4", "depot_1", "old_1"):  # the first of its website, or not complete
        assert history.get(f"/api/runs/{alone}/comparison").json() == {"previous": None, "new": [], "persisting": [], "gone": []}, alone
    assert history.get("/api/runs/unknown/comparison").status_code == 404


def test_the_report_compares_only_runs_of_the_same_website_and_kind(tmp_path) -> None:
    def run(run_id: str, url: str, mode: str = "exploratory"):
        return result(run_id, url, str(tmp_path), mode=mode, findings=[finding(1, "One")])

    for earlier in (run("a1", "http://a.test/"), run("b1", "http://b.test/"), run("a2", "http://a.test/", "autonomous")):
        write_reports(earlier)
    assert compare_with_previous(run("a3", "http://a.test/")).get("previous_run") == "a1"
    assert not compare_with_previous(run("c1", "http://c.test/")).get("previous_run")


# ----------------------------------------------------------------------
# Setup, protection and failures
# ----------------------------------------------------------------------

def test_the_setup_of_the_server_is_shown_without_secrets(empty) -> None:
    secrets = {"QA_API_KEY": "door-key-123", "AI_API_KEY": "model-key-456", "AI_PROVIDER": "openai", "AI_MODEL": "some-model", "QA_ALLOWED_HOST_TARGETS": "app.test:8080, 10.0.0.5", "QA_MAX_QUEUED_RUNS": "4"}
    with patch.dict(os.environ, secrets):
        answer = empty.get("/api/system", headers={"x-qa-api-key": "door-key-123"})
    system = answer.json()
    assert (system["access_key_required"], system["storage"], system["max_queued_runs"]) == (True, "SQLite", 4)
    assert system["allowed_host_targets"] == ["app.test:8080", "10.0.0.5"]
    assert system["mutation_targets"] == []
    assert system["limits"]["max_pages"] == {"min": 1, "max": 100}
    assert system["reasoning"] == {"mode": "model", "provider": "openai", "model": "some-model"}
    assert not [value for value in ("door-key-123", "model-key-456", "runs.sqlite") if value in answer.text]
    with patch.dict(os.environ, {"AI_API_KEY": "", "AI_PROVIDER": ""}):
        assert empty.get("/api/system").json()["reasoning"] == {"mode": "rules", "provider": "", "model": ""}


def test_the_history_needs_the_key_when_one_is_set(history) -> None:
    with patch.dict(os.environ, {"QA_API_KEY": "only-for-this-test"}):
        for path in HISTORY_ENDPOINTS:
            assert history.get(path).status_code == 401, path
            assert history.get(path, headers={"x-qa-api-key": "wrong"}).status_code == 401, path
            assert history.get(path, headers={"x-qa-api-key": "only-for-this-test"}).status_code == 200, path
        assert history.delete("/api/runs").status_code == history.delete("/api/runs/shop_1").status_code == 401
    assert history.get("/api/runs?limit=1").headers["X-Total-Count"] == "7"


def test_a_database_that_does_not_answer_is_an_error_and_not_an_empty_history(history) -> None:
    broken = RuntimeError("could not connect to postgresql://admin:hunter2@db/qa at C:\\private\\file")
    requests = (("GET", "/api/insights"), ("GET", "/api/defects"), ("GET", "/api/runs?limit=5"), ("GET", "/api/runs/shop_3/comparison"), ("DELETE", "/api/runs/shop_3"), ("DELETE", "/api/runs"))
    with patch.object(run_queries, "_init", side_effect=broken), patch("qa_agent.core.database._init", side_effect=broken):
        for method, path in requests:
            answer = history.request(method, path)
            assert answer.status_code == 503, path
            assert "hunter2" not in answer.text and "private" not in answer.text, path
    assert history.get("/api/runs?limit=1").headers["X-Total-Count"] == "7"


# ----------------------------------------------------------------------
# Deleting
# ----------------------------------------------------------------------

def _folder(root: Path, name: str, *files: str) -> Path:
    folder = root / name
    (folder / "evidence").mkdir(parents=True)
    for file in files:
        (folder / file).write_text("content", encoding="utf-8")
    return folder


def test_deleting_a_run_removes_its_results_and_its_folder(empty, tmp_path) -> None:
    store("first", "http://a.test", timedelta(days=1), findings=(("One", "low"),), tests=("passed",))
    store("second", "http://a.test", timedelta(days=0), findings=(("Two", "low"),))
    first, second = (_folder(tmp_path / "artifacts", name, "report.json", "evidence/a.png") for name in ("first", "second"))
    assert empty.delete("/api/runs/first").json() == {"deleted": "first"}
    assert not first.exists() and second.exists()
    assert _ids(empty.get("/api/runs?limit=5")) == ["second"]
    assert set(_defects(empty)) == {"Two"}


@pytest.mark.parametrize("name", ["%2e%2e", "%2e", "..%5Cprivate", "..%5C..%5Cprivate", "%2e%2e%2fprivate", "first%5Cevidence", "%20", "first%00"])
def test_no_address_can_delete_anything_but_the_folder_of_a_run(empty, tmp_path, name: str) -> None:
    store("first", "http://a.test", timedelta(days=1))
    own, private = _folder(tmp_path / "artifacts", "first", "report.json"), _folder(tmp_path, "private", "file.txt")
    assert empty.delete(f"/api/runs/{name}").status_code in (400, 404, 405)
    assert (private / "file.txt").is_file() and (own / "evidence").is_dir()


def test_deletion_itself_never_leaves_the_folder_of_the_runs(empty, tmp_path) -> None:
    own, private = _folder(tmp_path / "artifacts", "first", "report.json"), _folder(tmp_path, "private", "file.txt")
    for name in ("..", ".", "", "../private", str(private), "first/evidence"):
        delete_run(name)
    assert (private / "file.txt").is_file() and (own / "evidence").is_dir()


def test_deleting_all_runs_spares_everything_that_is_not_a_run(empty, tmp_path) -> None:
    root, elsewhere = tmp_path / "artifacts", tmp_path / "elsewhere"
    store("stored", "http://a.test", timedelta(days=1), findings=(("One", "low"),))
    with patch.dict(os.environ, {"QA_OUTPUT_DIR": str(elsewhere)}):
        store("custom", "http://a.test", timedelta(days=2))
    runs = [_folder(root, "stored", "report.json"), _folder(elsewhere, "custom", "report.json"), _folder(root, "forgotten", "report.json")]
    kept = [_folder(root, "baseline", "home.png"), _folder(root, "in_progress", "evidence/a.png"), _folder(elsewhere, "other", "notes.txt")]
    (root / "schedules.json").write_text("[]", encoding="utf-8")
    assert empty.delete("/api/runs").json() == {"deleted": True}
    assert not [folder for folder in runs if folder.exists()]
    assert not [folder for folder in kept if not folder.exists()] and (root / "schedules.json").is_file()
    assert empty.get("/api/runs?limit=5").headers["X-Total-Count"] == "0" and _defects(empty) == {}
