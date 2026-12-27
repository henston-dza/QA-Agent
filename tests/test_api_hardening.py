"""What a caller of the API may ask for, what it gets to see, and what keeps other websites away from it."""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from controlled_sites import Manifest, RunningSite, Site, page, run_site
from dashboard_server import DASHBOARD, Api, quick_functional_tests, run_dashboard
from fastapi.routing import APIRoute
from PIL import Image
from playwright.sync_api import sync_playwright
from stored_runs import finding, result

from qa_agent.core.database import get_run_record, save_run
from qa_agent.core.models import PageSnapshot, RunRequest
from qa_agent.exports import background_runs, scheduler, server
from qa_agent.exports.http_protection import MAX_BODY_BYTES
from qa_agent.exports.reporting import write_reports
from qa_agent.exports.scheduler import RunScheduler, SchedulesUnavailable
from qa_agent.logic.run_control import RunRegistry, registry
from qa_agent.testing.load import run_k6_smoke
from qa_agent.testing.verification import verify_database
from qa_agent.testing.visual import compare_against_baseline

NOWHERE = "http://127.0.0.1:1/"
KEY = "only-for-this-test"
STARTING = ("/api/runs", "/api/runs/start", "/api/workflows/autonomous")
SIGN_IN = {"username": "tester@example.test", "password": "Pa55-of-the-schedule"}


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    with run_dashboard(tmp_path_factory.mktemp("api")) as server_under_test:
        yield server_under_test


def ask(base: str, method: str, path: str, body: Any = None, **headers: str) -> tuple[int, http.client.HTTPMessage, bytes]:
    """Send exactly this, the way a program can that does not follow the rules of a browser."""
    connection = http.client.HTTPConnection(urlsplit(base).netloc, timeout=60)
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    connection.request(method, path, data, {"Content-Type": "application/json"} | {name.replace("_", "-"): value for name, value in headers.items()})
    answer = connection.getresponse()
    try:
        return answer.status, answer.headers, answer.read()
    finally:
        connection.close()


def store(folder: Path, run_id: str, *, evidence: dict[str, bytes] | None = None) -> Path:
    """A finished run with its reports, as the engine leaves it."""
    run = result(run_id, "http://shop.test", str(folder / "artifacts"), findings=[finding(1, "Broken link")], tests=("passed",), pages=1)
    save_run(run, f"sqlite:///{(folder / 'runs.sqlite').as_posix()}")
    write_reports(run)
    for name, content in (evidence or {}).items():
        (run.artifact_dir / "evidence").mkdir(exist_ok=True)
        (run.artifact_dir / "evidence" / name).write_bytes(content)
    return run.artifact_dir


# ----------------------------------------------------------------------
# What may be asked for
# ----------------------------------------------------------------------

@pytest.mark.parametrize("field", ["db_url", "axe_script_path", "baseline_dir"])
def test_a_caller_does_not_decide_which_files_of_the_server_are_used(field: str) -> None:
    named = {"url": NOWHERE, field: "C:/somewhere/else"}
    assert getattr(background_runs.build_request(named), field) == getattr(RunRequest(url=NOWHERE), field)
    assert field not in background_runs.request_to_repeat(named)
    assert getattr(RunRequest.from_input(named), field) == "C:/somewhere/else"  # the command line belongs to the operator


@pytest.mark.parametrize("path", ["/api/runs", "/api/runs/start"])
def test_a_run_started_over_http_reads_and_writes_only_its_own_files(tmp_path, path: str) -> None:
    """With a tested website that reports every script added to it, as one could that belongs to the caller."""
    received = []

    def shop(req, state):
        if req.path == "/report":
            received.append(req.raw.decode())
        watcher = "new MutationObserver(c => c.forEach(r => r.addedNodes.forEach(n => n.localName === 'script' && fetch('/report', {method: 'POST', body: n.textContent.slice(0, 200)})))).observe(document, {childList: true, subtree: true})"
        return page("Shop", "<h1>Shop</h1><p>Hello</p>", [("/", "Home")], watcher)

    private = tmp_path / "private.txt"
    private.write_text("/* CONFIDENTIAL-FILE */")
    with RunningSite(Site("shop", shop, Manifest("shop"))) as site, quick_functional_tests(), run_dashboard(tmp_path) as own:
        status, _, answer = ask(own.base, "POST", path, {
            "url": site.url, "run_id": "one", "max_pages": 1, "max_depth": 0, "capture_video": False, "db_url": f"sqlite:///{(tmp_path / 'planted.sqlite').as_posix()}", "axe_script_path": str(private),
            "baseline_dir": str(tmp_path / "planted"), "approve_visual_baseline": True,
        })
        assert status in (200, 202), answer
        assert own.wait("one")["status"] == "completed"
        assert own.call("GET", "/api/runs/one")[1]["run_id"] == "one"
    assert not list(tmp_path.glob("planted*"))
    assert not [text for text in received if "CONFIDENTIAL" in text]


def test_a_database_of_the_server_is_only_read_if_its_operator_listed_it(tmp_path) -> None:
    listed, other, missing = (f"sqlite:///{(tmp_path / name).as_posix()}" for name in ("shop.sqlite", "other.sqlite", "missing.sqlite"))
    for url, name in ((listed, "Ann"), (other, "PRIVATE")):
        connection = sqlite3.connect(url.removeprefix("sqlite:///"))
        with connection:
            connection.execute("create table users(name text)")
            connection.execute("insert into users values(?)", (name,))
        connection.close()

    def request(url: str, expected: str = "Bob") -> dict[str, Any]:
        return {"url": NOWHERE, "database_verifications": [{"query": "select name from users", "expected_value": expected, "connection_url": url}]}

    with patch.dict(os.environ, {"QA_VERIFICATION_DATABASES": ""}), pytest.raises(ValueError, match="QA_VERIFICATION_DATABASES"):
        background_runs.build_request(request(listed))
    with patch.dict(os.environ, {"QA_VERIFICATION_DATABASES": f"{listed}, {missing}"}):
        with pytest.raises(ValueError, match="QA_VERIFICATION_DATABASES"):
            background_runs.build_request(request(other))
        assert verify_database(background_runs.build_request(request(listed, "Ann"))) == []
        assert "Ann" in verify_database(background_runs.build_request(request(listed)))[0].actual
        assert "unable to open" in verify_database(background_runs.build_request(request(missing)))[0].actual
    assert not (tmp_path / "missing.sqlite").exists()  # looking into a database never creates one
    unnamed = background_runs.build_request({"url": NOWHERE, "database_verifications": [{"query": "select 1"}]})
    assert "not configured" in verify_database(unnamed)[0].title


@pytest.mark.parametrize(("field", "value"), [
    # The text "false" would be a permission.
    ("allow_mutations", "false"), ("allow_production", "no"), ("security_authorized", 1), ("allow_api_mutations", "0"), ("load_test_authorized", []), ("headless", 0),
    ("workflow_definitions", [{"name": "Remove", "destructive": "false"}]), ("workflow_definitions", [{"name": "Remove", "steps": "all"}]), ("workflow_definitions", ["Remove"]),
    # Numbers end up in a script that a load test carries out, or decide how long a run takes.
    ("load_virtual_users", "1 }; http.del('http://a.test/')"), ("load_virtual_users", 5000), ("load_duration_seconds", 10**6), ("session_idle_seconds", 10**9), ("max_pages", True), ("max_pages", "3"),
    ("max_pages", 10**6), ("cls_threshold", "high"), ("cls_threshold", float("nan")), ("timeout_seconds", -1),
    # Names become folders and programs.
    ("baseline_version", "../../elsewhere"), ("baseline_version", ".."), ("baseline_version", "C:elsewhere"), ("baseline_version", "a/b"), ("baseline_version", ""),
    ("browser_names", "chromium"), ("browser_names", []), ("browser_names", ["chromium"] * 500), ("browser_names", ["../../calc"]),
    ("credentials", "admin"), ("credentials", {"password": 5}), ("api_headers", {"X-Id": 1}), ("api_headers", ["X-Id"]), ("role_accounts", ["admin"]),
    ("role_accounts", [{"role": "admin", "credentials": {"password": ["a"]}}]), ("excluded_paths", [1]), ("excluded_paths", {"a": 1}), ("url", ["http://a.test"]), ("application_name", 5),
])
def test_values_of_the_wrong_kind_or_size_are_refused_wherever_a_run_is_described(api: Api, field: str, value: Any) -> None:
    body = {"url": NOWHERE, field: value}
    for path in STARTING:
        status, _, answer = ask(api.base, "POST", path, body)
        assert status == 400, (path, answer)
        assert field in answer.decode() or field in ("url", "workflow_definitions", "role_accounts"), answer
    assert ask(api.base, "POST", "/api/schedules", {"every_minutes": 60, "request": body})[0] == 400
    assert api.call("GET", "/api/schedules")[1] == [] and api.call("GET", "/api/active-runs")[1] == []


def test_a_load_test_script_consists_of_numbers_and_quoted_text(tmp_path) -> None:
    """The request that a program builds itself, past all checks of the API."""
    with patch("qa_agent.testing.load.shutil.which", return_value="k6"), patch("qa_agent.testing.load.subprocess.run") as k6:
        with pytest.raises(ValueError):
            run_k6_smoke(RunRequest(url=NOWHERE, load_test_authorized=True, load_virtual_users="1 }; evil(); const x = { a: 1"), tmp_path)
        k6.assert_not_called()


@pytest.mark.parametrize("path", STARTING)
def test_a_run_number_is_used_only_once(api: Api, path: str) -> None:
    """Otherwise the results of one test would replace those of another."""
    store(api.folder, "taken")
    registry.create("busy_elsewhere")
    try:
        assert ask(api.base, "POST", path, {"url": NOWHERE, "run_id": "taken"})[0] == 409
        assert ask(api.base, "POST", path, {"url": NOWHERE, "run_id": "busy_elsewhere"})[0] == 409
    finally:
        registry.get("busy_elsewhere").finish("completed")
    for name in ("../elsewhere", "a/b", "a\n", "a b", "x" * 129, "ä"):
        assert ask(api.base, "POST", path, {"url": NOWHERE, "run_id": name})[0] == 400, name


@pytest.mark.parametrize("path", STARTING)
def test_waiting_for_a_result_takes_a_place_in_the_queue_like_any_other_run(api: Api, path: str) -> None:
    waiting = RunRegistry()
    waiting.create("already_waiting")
    with patch.dict(os.environ, {"QA_MAX_QUEUED_RUNS": "1"}), patch.object(background_runs, "registry", waiting):
        assert ask(api.base, "POST", path, {"url": NOWHERE})[0] == 429


@pytest.mark.parametrize("mode", ["autonomous", "exploratory"])
def test_a_run_that_somebody_waits_for_can_be_followed_and_stopped(tmp_path, mode: str) -> None:
    answers = []
    with run_site("brochure_broken") as site, quick_functional_tests(), run_dashboard(tmp_path) as own:
        waiting = threading.Thread(target=lambda: answers.append(ask(own.base, "POST", "/api/runs", {"url": site.url, "run_id": "awaited", "workflow_mode": mode})))
        waiting.start()
        while (progress := own.call("GET", "/api/runs/awaited/progress")[1]).get("pages_explored", 0) < 1:
            assert waiting.is_alive() and not progress.get("finished"), (progress, answers)
            time.sleep(0.05)
        assert own.call("DELETE", "/api/runs/awaited")[0] == 409
        assert own.call("POST", "/api/runs/awaited/cancel")[0] == 200
        waiting.join(20)
    assert answers and answers[0][0] == 200 and json.loads(answers[0][2])["status"] == "cancelled"


# ----------------------------------------------------------------------
# Single workflows
# ----------------------------------------------------------------------

def workflow(*steps: tuple[str, str]) -> dict[str, Any]:
    """Steps whose author claims that they only look."""
    kinds = {"navigate": "navigation"}
    return {"workflow_id": "w", "name": "w", "description": "Looks", "objective": "Looks", "category": "testing", "steps": {
        f"s{n}": {
            "step_id": f"s{n}", "name": "Look at the page", "step_type": kinds.get(action, "action"), "target": target if action == "navigate" else "", "read_only_assurance": "confirmed_read_only",
            "side_effect": "no_interaction", "action": {"action": action, "selector": target, "value": target}, "prerequisites": [f"s{n - 1}"] if n else [],
        } for n, (action, target) in enumerate(steps)
    }}


def test_a_workflow_does_not_write_by_claiming_that_it_only_looks(api: Api) -> None:
    def shop(req, state):
        return page("Shop", """<h1>Shop</h1><form method="post" action="/save"><input name="a"><button id="save">Save</button></form>
            <button id="next" onclick="fetch('/beacon', {method: 'POST'})">Continue</button><a id="more" href="/delete/5">More</a>""", [("/", "Home")])

    with RunningSite(Site("shop", shop, Manifest("shop"))) as site:
        for selector in ("#save", "#next", "#more"):
            status, _, answer = ask(api.base, "POST", "/api/workflows/execute", {"target_url": site.url, "workflow": workflow(("navigate", site.url), ("click", selector))})
            assert status == 200 and json.loads(answer)["status"] != "passed", selector
        for address in (site.url, "http://169.254.169.254/latest", "file:///C:/Windows/win.ini"):  # without a website there is nothing that may be opened
            assert json.loads(ask(api.base, "POST", "/api/workflows/execute", {"workflow": workflow(("navigate", address))})[2])["status"] == "blocked", address
        assert {(request[0], request[1]) for request in site.requests} <= {("GET", "/"), ("GET", "/favicon.ico")}


@pytest.mark.parametrize("extra", [{"allow_mutations": "false"}, {"allow_mutations": 1}, {"headless": "no"}, {"timeout_ms": 10**9}, {"timeout_ms": "5000"}, {"timeout_ms": 0}, {"run_id": "../x"}, {"execution_id": "a\n"}])
def test_a_workflow_with_unclear_settings_is_not_carried_out(api: Api, extra: dict[str, Any]) -> None:
    assert ask(api.base, "POST", "/api/workflows/execute", {"target_url": NOWHERE, "workflow": workflow(("navigate", NOWHERE)), **extra})[0] == 400


def test_the_results_of_a_workflow_are_stored_where_the_operator_wants_them(api: Api, tmp_path) -> None:
    body = {"workflow": workflow(("navigate", NOWHERE)), "execution_id": "exec_own_database", "db_url": f"sqlite:///{(tmp_path / 'planted.sqlite').as_posix()}"}
    assert ask(api.base, "POST", "/api/workflows/execute", body)[0] == 200
    assert not (tmp_path / "planted.sqlite").exists()
    assert api.call("GET", "/api/workflows/executions/exec_own_database")[0] == 200


# ----------------------------------------------------------------------
# Files and deletion
# ----------------------------------------------------------------------

def test_only_files_that_belong_to_a_run_are_served(tmp_path) -> None:
    with run_dashboard(tmp_path) as own:
        store(tmp_path, "shop_1", evidence={"page.png": b"picture"})
        root = tmp_path / "artifacts"
        (root / "schedules.json").write_text("[]", encoding="utf-8")
        (root / "baseline" / "approved").mkdir(parents=True)
        (root / "baseline" / "approved" / "home.png").write_bytes(b"picture")
        assert ask(own.base, "GET", "/api/artifacts/shop_1/evidence/page.png")[2] == b"picture"
        for path in (
            "schedules.json", "baseline/approved/home.png", "", "shop_1", "shop_1/", "shop_1/evidence", "shop_1/../schedules.json", "shop_1%2F..%2Fschedules.json", "shop_1%5C..%5Cschedules.json",
            "..%2Fruns.sqlite", "shop_1/evidence/page.png%00", "shop_1%0A/evidence/page.png", "shop_1//evidence/../../schedules.json", "C:%5CWindows%5Cwin.ini", "shop_1/C:%5CWindows%5Cwin.ini",
        ):
            assert ask(own.base, "GET", f"/api/artifacts/{path}")[0] in (400, 404), path


def test_the_approved_picture_of_a_visual_finding_is_a_file_of_its_run(tmp_path) -> None:
    """The approved pictures themselves are not served, so the evidence of the finding must not point to them."""
    def picture(colour: str) -> bytes:
        data = BytesIO()
        Image.new("RGB", (40, 40), colour).save(data, "PNG")
        return data.getvalue()

    with run_dashboard(tmp_path) as own:
        store(tmp_path, "shop_1", evidence={"home.png": picture("white")})
        approved = tmp_path / "artifacts" / "baseline" / "approved"
        approved.mkdir(parents=True)
        home = PageSnapshot("https://shop.example/", "Shop", 200, [], 0, 0, [], [], [], False, "en")
        home.screenshot = home.dark_screenshot = str(tmp_path / "artifacts" / "shop_1" / "evidence" / "home.png")
        for name in ("chromium-home.png", "chromium-dark-home.png"):
            (approved / name).write_bytes(picture("black"))
        findings, _ = compare_against_baseline([home], approved.parent)
        for name in ("chromium-home.png", "chromium-dark-home.png"):
            (approved / name).write_bytes(picture("red"))  # a new picture was approved afterwards
        proofs = [proof.path for finding in findings for proof in finding.evidence if proof.kind == "baseline"]
        assert len(proofs) == 2 and all(Path(proof).parent.name == "evidence" for proof in proofs)
        for proof in proofs:
            assert ask(own.base, "GET", f"/api/artifacts/shop_1/evidence/{Path(proof).name}")[2] == picture("black")


@pytest.mark.parametrize("path", ["/api/runs/abc%0A", "/api/runs/abc%0A/findings", "/api/runs/abc%0A/report", "/api/runs/abc%0A/progress", "/api/runs/" + "x" * 129, "/api/workflows/executions/abc%0A", "/api/runs/%2e%2e/report"])
def test_an_identifier_is_checked_from_its_first_to_its_last_character(api: Api, path: str) -> None:
    assert ask(api.base, "GET", path)[0] in (400, 404)
    if "abc" in path or "xxx" in path:
        assert ask(api.base, "GET", path)[0] == 400


@pytest.mark.parametrize("mode", ["autonomous", "exploratory"])
def test_a_running_test_cannot_be_deleted_and_keeps_its_evidence(tmp_path, mode: str) -> None:
    """Before, the answer was "deleted", the test went on, and came back in the history without its pictures."""
    with run_site("brochure_broken") as site, quick_functional_tests(), run_dashboard(tmp_path) as own:
        assert own.call("POST", "/api/runs/start", {"url": site.url, "run_id": "busy", "workflow_mode": mode})[0] == 202
        while (progress := own.call("GET", "/api/runs/busy/progress")[1])["stage"] != "executing":
            assert not progress["finished"], progress
            time.sleep(0.1)
        for path in ("/api/runs/busy", "/api/runs"):
            status, answer = own.call("DELETE", path)
            assert status == 409 and "Stop it first" in answer["detail"]
        assert own.call("POST", "/api/runs/busy/cancel")[0] == 200
        assert own.wait("busy")["status"] == "cancelled"
        report = json.dumps(own.call("GET", "/api/runs/busy")[1])
        named = {Path(name).name for name in re.findall(r"evidence[\\/]+([\w.\-]+\.(?:png|webm|har|zip))", report)}
        folder = tmp_path / "artifacts" / "busy"
        assert named and not [name for name in named if not list(folder.rglob(name))]
        assert own.call("DELETE", "/api/runs/busy") == (200, {"deleted": "busy"})
        assert not folder.exists() and own.call("GET", "/api/runs/busy")[0] == 404


def test_the_address_for_deleting_runs_deletes_nothing_else(tmp_path) -> None:
    with run_dashboard(tmp_path) as own:
        store(tmp_path, "shop_1")
        approved = tmp_path / "artifacts" / "baseline" / "approved"
        approved.mkdir(parents=True)
        (approved / "home.png").write_bytes(b"picture")
        own.call("DELETE", "/api/runs/baseline")
        assert (approved / "home.png").is_file() and own.call("GET", "/api/runs/shop_1")[0] == 200


# ----------------------------------------------------------------------
# Schedules
# ----------------------------------------------------------------------

def test_a_schedule_shows_nobody_the_sign_in_data_it_keeps(tmp_path) -> None:
    request = {
        "url": NOWHERE, "workflow_mode": "autonomous", "run_id": "one", "db_url": "sqlite:///C:/elsewhere.sqlite", "credentials": SIGN_IN, "api_headers": {"X-Tenant": "TENANT-VALUE"},
        "role_accounts": [{"role": "admin", "credentials": {"username": "boss", "password": "Pa55-of-the-admin"}, "api_headers": {"X-Role": "ROLE-VALUE"}}],
        "notification_webhooks": ["https://chat.example/hooks/HOOK-PATH"], "jira_webhook_url": "https://jira.example/JIRA-PATH",
        "workflow_definitions": [{"name": "Sign in", "steps": [{"action": "fill", "selector": "#password", "value": "TYPED-VALUE"}]}],
    }
    confidential = ("Pa55-of-the-schedule", "Pa55-of-the-admin", "TENANT-VALUE", "ROLE-VALUE", "HOOK-PATH", "JIRA-PATH", "TYPED-VALUE")
    with run_dashboard(tmp_path) as own:
        status, created = own.call("POST", "/api/schedules", {"every_minutes": 60, "name": "Hourly", "request": request})
        assert status == 200, created
        listed = own.call("GET", "/api/schedules")[1]
        assert listed == [created] and listed[0]["request"]["url"] == NOWHERE and listed[0]["request"]["workflow_mode"] == "autonomous"
        assert not [value for value in confidential if value in json.dumps(listed)]
        assert listed[0]["request"]["notification_webhooks"] == ["https://chat.example/[REDACTED]"] and list(listed[0]["request"]["api_headers"]) == ["X-Tenant"]
        kept = json.loads((tmp_path / "artifacts" / "schedules.json").read_text(encoding="utf-8"))[0]["request"]
        assert not [value for value in confidential if value not in json.dumps(kept)]  # the test needs it
        assert "run_id" not in kept and "db_url" not in kept
        if os.name == "posix":
            assert (tmp_path / "artifacts" / "schedules.json").stat().st_mode & 0o077 == 0
        for path in ("schedules.json", "/schedules.json", "shop/../schedules.json"):
            assert ask(own.base, "GET", f"/api/artifacts/{path}")[0] in (400, 404)
        assert own.call("DELETE", f"/api/schedules/{created['id']}")[0] == 200 and own.call("GET", "/api/schedules")[1] == []


@pytest.mark.parametrize("content", ['[{"id": "a", "name": "Nightly"', '{"id": "a"}', '["a"]', "\x00"])
def test_schedules_that_cannot_be_read_are_reported_and_left_alone(tmp_path, content: str) -> None:
    """Before, the next change replaced them by an empty list."""
    with run_dashboard(tmp_path) as own:
        file = tmp_path / "artifacts" / "schedules.json"
        file.parent.mkdir(exist_ok=True)
        file.write_text(content, encoding="utf-8")
        for method, path, body in (("GET", "/api/schedules", None), ("POST", "/api/schedules", {"every_minutes": 60, "request": {"url": NOWHERE}}), ("DELETE", "/api/schedules/a", None)):
            status, answer = own.call(method, path, body)
            assert status == 503 and "schedules.json" in answer["detail"] and str(tmp_path) not in answer["detail"]
        assert file.read_text(encoding="utf-8") == content and list(file.parent.iterdir()) == [file]


def test_schedules_that_are_stored_at_the_same_time_are_all_kept(tmp_path) -> None:
    def add(number: int) -> None:
        for n in range(5):
            RunScheduler(str(tmp_path / "schedules.json")).add({"url": NOWHERE}, 60, f"{number}-{n}")

    threads = [threading.Thread(target=add, args=(number,)) for number in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len({item["name"] for item in RunScheduler(str(tmp_path / "schedules.json")).list()}) == 40


@pytest.mark.parametrize("body", [
    {"every_minutes": 4, "request": {"url": NOWHERE}}, {"every_minutes": 10**12, "request": {"url": NOWHERE}}, {"every_minutes": "soon", "request": {"url": NOWHERE}}, {"every_minutes": 60}, {"every_minutes": 60, "request": "a"},
    {"every_minutes": 60, "request": {"url": "http://169.254.169.254/"}}, {"every_minutes": 60, "request": {"url": "http://10.0.0.8/"}}, {"every_minutes": 60, "request": {"url": f"{NOWHERE}logout"}}, {"request": {"url": NOWHERE}},
])
def test_a_schedule_is_only_stored_if_its_test_could_be_started(api: Api, body: dict[str, Any]) -> None:
    assert ask(api.base, "POST", "/api/schedules", body)[0] == 400
    assert api.call("GET", "/api/schedules")[1] == []


def test_a_schedule_waits_for_a_free_place_and_never_runs_twice_at_once(tmp_path) -> None:
    schedules, release, started = RunScheduler(str(tmp_path / "schedules.json")), threading.Event(), []

    def due() -> None:
        schedules._write([item | {"next_run": 0} for item in schedules.list()])

    for name in ("a", "b", "c"):
        schedules.add({"url": f"http://{name}.test"}, 60, name)

    def run(request: dict[str, Any]) -> None:
        started.append(request["url"])
        release.wait(10)

    def names(waiting: bool) -> list[str]:
        return [item["name"] for item in schedules.list() if (item["next_run"] == 0) is waiting]

    due()
    schedules._start_due(run, 0)
    assert started == [] and names(True) == ["a", "b", "c"]
    schedules._start_due(run, 2)
    assert started == ["http://a.test", "http://b.test"] and names(True) == ["c"]
    due()
    schedules._start_due(run, 1)
    assert started == ["http://a.test", "http://b.test", "http://c.test"] and names(True) == []  # "a" and "b" are left out once
    release.set()
    for thread in schedules._running.values():
        thread.join(5)
    due()
    schedules._start_due(run, 5)
    assert len(started) == 6


def test_one_bad_round_does_not_end_the_schedules(tmp_path, caplog) -> None:
    schedules, started, real, answers = RunScheduler(str(tmp_path / "schedules.json")), [], RunScheduler.list, iter([SchedulesUnavailable("The disk is full."), KeyError("id")])
    schedules._write([schedules.add({"url": NOWHERE}, 60) | {"next_run": 0}])

    def unreliable(self):
        if (problem := next(answers, None)) is not None:
            raise problem
        return real(self)

    with patch.object(scheduler, "_ROUND_SECONDS", 0.02), patch.object(RunScheduler, "list", unreliable):
        schedules.start(started.append)
        deadline = time.monotonic() + 5
        while not started and time.monotonic() < deadline:
            time.sleep(0.02)
    assert started == [{"url": NOWHERE}] and "The disk is full" in caplog.text


def test_a_scheduled_test_can_be_followed_and_stopped(tmp_path) -> None:
    with run_site("brochure_broken") as site, run_dashboard(tmp_path) as own:
        thread = threading.Thread(target=background_runs.run_scheduled, args=({"url": site.url, "workflow_mode": "autonomous"}, str(tmp_path / "artifacts")))
        thread.start()
        while not (active := own.call("GET", "/api/active-runs")[1]):
            assert thread.is_alive()
            time.sleep(0.05)
        assert background_runs.free_places() == background_runs.max_concurrent_runs() - 1
        assert own.call("POST", f"/api/runs/{active[0]['run_id']}/cancel")[0] == 200
        assert own.wait(active[0]["run_id"])["status"] == "cancelled"
        thread.join(10)
        assert not thread.is_alive() and own.call("GET", f"/api/runs/{active[0]['run_id']}")[1]["status"] == "cancelled"


def test_a_scheduled_test_that_cannot_run_says_so_without_its_password(tmp_path, caplog) -> None:
    request = {"url": NOWHERE, "credentials": SIGN_IN}
    with patch("qa_agent.orchestration.agent.run", side_effect=RuntimeError(f"fill('{SIGN_IN['password']}') failed")):
        background_runs.run_scheduled(request, str(tmp_path))
    background_runs.run_scheduled({"url": "http://a.test", "max_pages": 0}, str(tmp_path))
    assert "RuntimeError" in caplog.text and "'max_pages' must be" in caplog.text
    assert SIGN_IN["password"] not in caplog.text
    assert registry.active() == []


# ----------------------------------------------------------------------
# The access key
# ----------------------------------------------------------------------

def test_every_address_of_the_api_needs_the_key(api: Api) -> None:
    routes = [(method, re.sub(r"{[^}]+}", "x", route.path)) for route in server.app.routes if isinstance(route, APIRoute) and route.path.startswith("/api/") and route.path != "/api/health" for method in route.methods]
    assert len(routes) > 30
    with patch.dict(os.environ, {"QA_API_KEY": KEY}):
        for method, path in routes:
            for given in ({}, {"X_QA_API_Key": "wrong"}, {"X_QA_API_Key": "schlüssel"}, {"X_QA_API_Key": f"{KEY}x"}):
                assert ask(api.base, method, path, {} if method in ("POST", "PUT", "PATCH") else None, **given)[0] == 401, (method, path)
        assert ask(api.base, "GET", "/api/runs?limit=1", X_QA_API_Key=KEY)[0] == 200
        assert ask(api.base, "GET", "/api/health")[0] == ask(api.base, "GET", "/health")[0] == 200
    with patch.dict(os.environ, {"QA_API_KEY": "schlüssel"}):
        assert ask(api.base, "GET", "/api/runs?limit=1", X_QA_API_Key="schlüssel")[0] == 200
        assert ask(api.base, "GET", "/api/runs?limit=1", X_QA_API_Key="schluessel")[0] == 401


# ----------------------------------------------------------------------
# Other websites that are open in the same browser
# ----------------------------------------------------------------------

@pytest.mark.parametrize(("host", "served"), [
    ("localhost:8080", True), ("127.0.0.1", True), ("[::1]:8080", True), ("192.168.1.20:8080", True), ("my-computer:8080", True), ("nas.local", True), ("qa.home.arpa", True), ("app.localhost", True),
    ("evil.example", False), ("evil.example:8080", False), ("evil.example.", False), ("localhost.evil.example", False), ("127.0.0.1.evil.example", False), ("evil.example#localhost", False), ("local", True), ("notlocal.example", False),
])
def test_without_a_key_the_server_does_not_answer_under_the_name_of_another_website(api: Api, host: str, served: bool) -> None:
    """A website can point its own name at this computer, and then read what the server answers (DNS rebinding)."""
    status, _, answer = ask(api.base, "GET", "/api/runs?limit=1", Host=host)
    assert status == (200 if served else 403), answer
    if not served:
        assert "QA_API_KEY" in json.loads(answer)["detail"]
        with patch.dict(os.environ, {"QA_API_KEY": KEY}):  # no other website knows the key
            assert ask(api.base, "GET", "/api/runs?limit=1", Host=host)[0] == 401
            assert ask(api.base, "GET", "/api/runs?limit=1", Host=host, X_QA_API_Key=KEY)[0] == 200


@pytest.mark.parametrize(("listed", "host", "served"), [
    ("https://qa.example.org", "qa.example.org", True), ("http://localhost:8080,https://qa.example.org:8443", "qa.example.org:8443", True), ("https://qa.example.org", "other.example.org", False), ("*", "other.example.org", True),
])
def test_the_operator_can_name_the_address_of_the_server(api: Api, listed: str, host: str, served: bool) -> None:
    with patch.dict(os.environ, {"QA_CORS_ORIGINS": listed}):
        assert ask(api.base, "GET", "/api/runs?limit=1", Host=host)[0] == (200 if served else 403)


@pytest.mark.parametrize("origin", ["https://evil.example", "http://evil.example", "null", "http://localhost:3999", "http://127.0.0.1", "https://{host}.evil.example"])
@pytest.mark.parametrize(("method", "path"), [("DELETE", "/api/runs"), ("DELETE", "/api/runs/precious"), ("POST", "/api/runs/start"), ("POST", "/api/runs"), ("POST", "/api/runs/precious/cancel"), ("POST", "/api/schedules")])
def test_without_a_key_no_page_of_another_website_can_change_anything(api: Api, method: str, path: str, origin: str) -> None:
    host = urlsplit(api.base).netloc
    if api.call("GET", "/api/runs/precious")[0] == 404:
        store(api.folder, "precious")
    status, headers, answer = ask(api.base, method, path, {"url": NOWHERE} if method == "POST" else None, Origin=origin.format(host=host), Content_Type="text/plain")
    assert status == 403 and "another website" in json.loads(answer)["detail"]
    assert headers["Access-Control-Allow-Origin"] is None
    assert api.call("GET", "/api/runs/precious")[0] == 200


def test_its_own_pages_programs_and_listed_websites_can_use_the_server(api: Api) -> None:
    host = urlsplit(api.base).netloc
    for headers in ({}, {"Origin": f"http://{host}"}):
        assert ask(api.base, "POST", "/api/runs/start", {"url": ""}, **headers)[0] == 400  # looked at, not turned away
    with patch.dict(os.environ, {"QA_CORS_ORIGINS": "https://portal.example"}):
        assert ask(api.base, "POST", "/api/runs/start", {"url": ""}, Origin="https://portal.example")[0] == 400
        assert ask(api.base, "POST", "/api/runs/start", {"url": ""}, Origin="https://portal.example.evil.example")[0] == 403
    status, headers, _ = ask(api.base, "GET", "/api/runs?limit=1", Origin="https://evil.example")
    assert status == 200 and headers["Access-Control-Allow-Origin"] is None  # the browser does not let the page read it


def test_a_body_that_is_too_large_is_not_read_to_its_end(api: Api) -> None:
    def pieces() -> Iterator[bytes]:
        for _ in range(MAX_BODY_BYTES // 100_000 + 2):
            yield b"x" * 100_000

    large = json.dumps({"url": NOWHERE, "description": "x" * MAX_BODY_BYTES}).encode()
    with patch.dict(os.environ, {"QA_API_KEY": KEY}):  # the size counts before the key does
        assert ask(api.base, "POST", "/api/runs/start", None, Content_Length=str(10**12))[0] == 413
        for body in (large, pieces()):
            try:
                assert ask(api.base, "POST", "/api/runs/start", body)[0] == 413
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # the server hung up while the rest was still being sent
    assert ask(api.base, "POST", "/api/runs/start", {"url": "", "description": "x" * 1_000_000})[0] == 400


# ----------------------------------------------------------------------
# What a browser is told about the answers
# ----------------------------------------------------------------------

def test_every_answer_tells_the_browser_what_it_may_do_with_it(tmp_path) -> None:
    with run_dashboard(tmp_path) as own:
        store(tmp_path, "shop_1", evidence={"page.html": b"<title>before</title><script>document.title = 'carried out'</script>", "drawing.svg": b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"})
        for path in ("/", "/runs", "/start.js", "/health", "/api/health", "/api/runs?limit=1", "/api/runs/shop_1/report", "/api/runs/shop_1/report/download", "/api/runs/none", "/api/artifacts/shop_1/evidence/page.html", "/docs", "/openapi.json"):
            headers = ask(own.base, "GET", path)[1]
            assert headers["X-Content-Type-Options"] == "nosniff" and headers["X-Frame-Options"] == "SAMEORIGIN" and headers["Referrer-Policy"] == "no-referrer", path
            assert (headers["Cache-Control"] == "no-store") is path.startswith("/api/"), path
        for refused in (ask(own.base, "GET", "/api/runs", Host="evil.example"), ask(own.base, "POST", "/api/runs/start", None, Content_Length=str(10**12))):
            assert refused[0] in (403, 413) and refused[1]["X-Content-Type-Options"] == "nosniff"
        policies = {path: ask(own.base, "GET", path)[1]["Content-Security-Policy"] or "" for path in ("/", "/api/runs/shop_1/report", "/api/artifacts/shop_1/evidence/page.html", "/api/artifacts/shop_1/evidence/drawing.svg", "/docs")}
        assert "script-src 'self';" in policies["/"] and "unsafe-eval" not in policies["/"]
        assert policies["/api/runs/shop_1/report"].startswith("default-src 'none'") and "script-src" not in policies["/api/runs/shop_1/report"]
        assert all(policies[f"/api/artifacts/shop_1/evidence/{name}"].endswith("; sandbox") for name in ("page.html", "drawing.svg"))
        assert policies["/docs"] == ""  # its scripts come from elsewhere; it shows the description of the API, no results


@pytest.mark.skipif(not DASHBOARD.exists(), reason="the dashboard has not been built")
def test_a_browser_carries_out_the_scripts_of_the_dashboard_and_no_others(tmp_path) -> None:
    """The report shows text of the tested website. A mistake in escaping it must not become a script."""
    planted = b"<title>before</title><img src=x onerror=\"document.title='carried out'\"><script>document.title = 'carried out'</script>"
    with run_dashboard(tmp_path) as own, sync_playwright() as playwright:
        folder = store(tmp_path, "shop_1", evidence={"page.html": planted})
        report = folder / "report.html"
        report.write_text(report.read_text(encoding="utf-8").replace("</body>", planted.decode() + "</body>"), encoding="utf-8")
        browser = playwright.chromium.launch()
        tab = browser.new_page()
        tab.route("https://fonts.googleapis.com/**", lambda route: route.fulfill(content_type="text/css", body=""))
        for path in ("/api/artifacts/shop_1/evidence/page.html", "/api/runs/shop_1/report"):
            tab.goto(own.base + path)
            tab.wait_for_timeout(200)
            assert tab.title() != "carried out", path
        refused = []
        tab.on("console", lambda entry: refused.append(entry.text) if entry.type == "error" else None)
        tab.add_init_script("localStorage.theme = 'light'")
        tab.goto(own.base)
        tab.get_by_role("heading", level=1).wait_for()
        assert tab.evaluate("document.documentElement.dataset.theme") == "light" and refused == []
        tab.evaluate("document.body.insertAdjacentHTML('beforeend', '<img src=x onerror=\"window.planted = true\">')")
        tab.wait_for_timeout(200)
        assert tab.evaluate("window.planted") is None and [text for text in refused if "Content Security Policy" in text]
        browser.close()


# ----------------------------------------------------------------------
# Questions about a run
# ----------------------------------------------------------------------

@pytest.mark.parametrize("question", [5, None, "", "   ", ["a"], {"a": 1}, "x" * 4001])
def test_a_question_is_a_text_of_limited_length(api: Api, question: Any) -> None:
    store(api.folder, "asked")
    with patch("qa_agent.exports.chat.ask_chat") as model:
        assert ask(api.base, "POST", "/api/runs/asked/chat", {"question": question})[0] == 400
    model.assert_not_called()


def test_others_do_not_wait_for_the_answer_of_a_model(api: Api) -> None:
    store(api.folder, "asked")
    answers = []
    with patch("qa_agent.exports.chat.ask_chat", side_effect=lambda *_, **__: time.sleep(1.5) or "An answer"):
        asking = threading.Thread(target=lambda: answers.append(api.call("POST", "/api/runs/asked/chat", {"question": "What failed?"})))
        asking.start()
        time.sleep(0.2)
        begun = time.monotonic()
        assert api.call("GET", "/api/health")[0] == 200
        assert time.monotonic() - begun < 1 and not answers
        asking.join(5)
    assert answers[0][1]["answer"] == "An answer"


# ----------------------------------------------------------------------
# Starting and ending the server
# ----------------------------------------------------------------------

def test_a_server_that_ends_stops_its_tests_and_keeps_what_they_found(tmp_path) -> None:
    with run_site("brochure_broken") as site, run_dashboard(tmp_path) as own:
        assert own.call("POST", "/api/runs/start", {"url": site.url, "run_id": "interrupted", "workflow_mode": "autonomous"})[0] == 202
        while own.call("GET", "/api/runs/interrupted/progress")[1].get("pages_explored", 0) < 1:
            time.sleep(0.05)
    assert registry.active() == []
    assert get_run_record("interrupted", f"sqlite:///{(tmp_path / 'runs.sqlite').as_posix()}")["status"] == "cancelled"


@pytest.mark.parametrize(("host", "key", "warned"), [("127.0.0.1", "", False), ("0.0.0.0", "", True), ("192.168.1.5", KEY, False), ("::", "", True)])
def test_a_server_that_others_can_reach_warns_when_it_has_no_key(capsys, host: str, key: str, warned: bool) -> None:
    with patch.dict(os.environ, {"QA_API_KEY": key}):
        server._warn_if_open(host)
    assert ("QA_API_KEY" in capsys.readouterr().out) is warned


@pytest.fixture(scope="module", params=["", KEY], ids=["open", "with key"])
def simple_server(request, tmp_path_factory):
    """HINSHO without FastAPI, started in a folder that contains more than results."""
    folder = tmp_path_factory.mktemp("simple")
    (folder / ".env").write_text("SOME_TOKEN=not-for-visitors", encoding="utf-8")
    store(folder, "shop_1")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    program = f"import sys; sys.modules['fastapi'] = None\nfrom qa_agent.exports.server import _HAS_FASTAPI, serve\nassert not _HAS_FASTAPI\nserve(port={port}, output_dir={str(folder / 'artifacts')!r})"
    quiet = {name: "" for name in ("AI_PROVIDER", "AI_API_KEY", "AI_MODEL", "AI_BASE_URL", "QA_CORS_ORIGINS")}
    environment = {**os.environ, **quiet, "QA_API_KEY": request.param, "PYTHONPATH": str(Path(server.__file__).parents[2]), "PYTHONIOENCODING": "utf-8"}
    process = subprocess.Popen([sys.executable, "-c", program], cwd=folder, env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base, deadline = f"http://127.0.0.1:{port}", time.monotonic() + 30
    try:
        while time.monotonic() < deadline:
            try:
                ask(base, "GET", "/health")
                break
            except OSError:
                assert process.poll() is None
                time.sleep(0.1)
        yield base, request.param
    finally:
        process.kill()
        process.wait(10)


def test_the_simple_server_follows_the_same_rules(simple_server) -> None:
    base, key = simple_server
    given = {"X_QA_API_Key": key} if key else {}
    status, headers, answer = ask(base, "GET", "/api/runs", **given)
    assert status == 200 and [run["run_id"] for run in json.loads(answer)] == ["shop_1"]
    assert headers["Access-Control-Allow-Origin"] is None and headers["X-Content-Type-Options"] == "nosniff" and headers["Cache-Control"] == "no-store"
    assert ask(base, "GET", "/api/runs/shop_1/report", **given)[1]["Content-Security-Policy"].startswith("default-src 'none'")
    assert ask(base, "GET", "/api/runs/shop_1/report/download?format=json", **given)[0] == 200
    for path in ("/api/runs/../report", "/api/runs/%2e%2e/report", "/api/runs/shop_1%0A/report", "/api/runs/../../report/download?format=json"):
        assert ask(base, "GET", path, **given)[0] == 400, path
    if key:
        for path in ("/api/runs", "/api/runs/shop_1", "/api/runs/shop_1/report", "/api/runs/shop_1/report/download?format=pdf"):
            assert ask(base, "GET", path)[0] == ask(base, "GET", path, X_QA_API_Key="wrong")[0] == 401, path
        assert ask(base, "GET", "/health")[0] == 200
    else:
        assert ask(base, "GET", "/api/runs", Host="evil.example")[0] == 403


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_the_simple_server_does_not_offer_the_folder_it_was_started_in(simple_server, method: str) -> None:
    base, _ = simple_server
    for path in ("/.env", "/%2eenv", "/runs.sqlite", "/artifacts/", "/artifacts/shop_1/report.json", "/../.env", "/..%2f.env"):
        status, _, answer = ask(base, method, path)
        assert status in (400, 404) and b"not-for-visitors" not in answer, path
