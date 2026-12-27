"""What a run is told in confidence must not appear in anything it leaves behind."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import quote, quote_plus
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from controlled_sites import Manifest, RunningSite, Site, page, redirect
from stored_runs import finding, result

from qa_agent.browsering.functional_executor import FunctionalExecutor
from qa_agent.browsering.recordings import clean_recording
from qa_agent.core.database import get_run_record, save_run
from qa_agent.core.models import Credentials, FunctionalAction, RoleAccount, RunRequest, TestCase, WorkflowDefinition, WorkflowStep, public_request
from qa_agent.core.redaction import REDACTED, Secrets, redact_text, traceback_for_log, without_path
from qa_agent.exports.reporting import write_reports
from qa_agent.orchestration.agent import run

PASSWORD, SESSION = "Pa55-\"MAIN\"-zz&%", "SESSION-VALUE-abc123"
SECRETS = {
    "password": PASSWORD, "password of a role": "Pa55-ROLE-yy", "header": "CUSTOM-HEADER-11aa", "header of a role": "ROLE-HEADER-22bb", "webhook": "HOOK-PATH-33cc", "jira": "JIRA-PATH-44dd",
    "typed": "TYPED-VALUE-66ff", "session": SESSION, "token in an address": "ADDRESS-TOKEN-77gg",
}


def request_with_secrets(url: str = "http://shop.test/", **settings: Any) -> RunRequest:
    return RunRequest(url=url, credentials=Credentials("tester@example.test", PASSWORD, authenticated_selector="#never-there"), api_headers={"X-Tenant-Key": SECRETS["header"], "Accept-Language": "en"},
                      role_accounts=[RoleAccount("admin", Credentials("boss", SECRETS["password of a role"]), {"X-Role-Token": SECRETS["header of a role"]})],
                      notification_webhooks=[f"http://127.0.0.1:9/services/{SECRETS['webhook']}"], jira_webhook_url=f"http://127.0.0.1:9/{SECRETS['jira']}",
                      workflow_definitions=[WorkflowDefinition("Enter a code", [WorkflowStep("fill", "#one-time-token", SECRETS["typed"])])], **settings)


def spellings(secret: str) -> set[bytes]:
    """Every form in which a value can stand in an address, a form, a JSON text or a page."""
    forms = {secret, quote(secret, safe=""), quote_plus(secret), json.dumps(secret)[1:-1], json.dumps(json.dumps(secret)[1:-1])[1:-1], secret.replace("&", "&amp;").replace('"', "&quot;"), secret.replace("&", "&amp;")}
    return {form.encode() for form in forms}


def left_behind(folder: Path) -> dict[str, set[str]]:
    """Which secret can be found in which file, also in those of archives."""
    found: dict[str, set[str]] = {}
    for file in (file for file in folder.rglob("*") if file.is_file()):
        parts = [(file.name, file.read_bytes())]
        if file.suffix in (".zip", ".xlsx"):
            with ZipFile(file) as archive:
                parts = [(f"{file.name}/{name}", archive.read(name)) for name in archive.namelist()]
        for place, content in parts:
            for name, secret in SECRETS.items():
                if any(form in content for form in spellings(secret)):
                    found.setdefault(name, set()).add(place)
    return found


def shop(req, state):
    """A website that hands out a session, shows what was typed, and names a token in an address."""
    if req.path == "/login" and req.method == "POST":
        state.setdefault("typed", []).append(req.form.get("password"))
        if req.form.get("password") == PASSWORD:
            answer = redirect("/home")
            answer.headers = {**(answer.headers or {}), "Set-Cookie": f"sid={SESSION}; Path=/"}
            return answer
        return page("Sign in", "<h1>Sign in</h1><p role='alert'>Wrong password</p>", [("/", "Start")])
    if req.path == "/home":
        return page("Home", "<h1>Home</h1><p>Hello</p>", [("/", "Start"), (f"/invitation?token={SECRETS['token in an address']}", "Invitation")])
    return page("Sign in", """<h1>Sign in</h1><form method="post" action="/login"><label>User <input name="username" autocomplete="username"></label>
        <label>Password <input type="password" name="password"></label><button type="submit">Sign in</button></form>""", [("/home", "Home")])


@pytest.mark.parametrize("mode", ["exploratory", "autonomous"])
def test_a_run_leaves_no_secret_in_its_reports_recordings_history_or_log(tmp_path, caplog, capfd, mode: str) -> None:
    executed, whole_suite = [], FunctionalExecutor.execute_suite

    def only_sign_in(self, tests, browser=None):  # the other tests of the fixed plan type nothing confidential
        chosen = [test for test in tests if test.id == "FUNC-AUTH-003"]
        whole_suite(self, chosen, browser)
        executed.extend(chosen)
        return tests

    caplog.set_level("DEBUG")
    with RunningSite(Site("shop", shop, Manifest("shop"))) as site, patch.object(FunctionalExecutor, "execute_suite", only_sign_in):
        finished = run(request_with_secrets(site.url, workflow_mode=mode, max_pages=4, max_depth=2, allow_mutations=True, capture_har=True, db_url=f"sqlite:///{(tmp_path / 'runs.sqlite').as_posix()}"), str(tmp_path / "artifacts"))
        assert PASSWORD in site.state["typed"]  # it was really used
    assert finished.status == "completed"
    assert left_behind(tmp_path) == {}
    log = caplog.text + "".join(capfd.readouterr())
    assert not [name for name, secret in SECRETS.items() if any(form.decode() in log for form in spellings(secret))]
    if mode == "exploratory":
        assert executed[0].status != "passed"  # then there is a recording of it
        evidence = finished.artifact_dir / "evidence"
        with ZipFile(evidence / "FUNC-AUTH-003_trace.zip") as trace:
            assert any(name.endswith(".trace") for name in trace.namelist()) and trace.testzip() is None
            assert REDACTED in trace.read(next(name for name in trace.namelist() if name.endswith(".trace"))).decode("utf-8")
        assert len(json.loads((evidence / "chromium.har").read_text(encoding="utf-8"))["log"]["entries"]) >= 2
    shown = json.loads((finished.artifact_dir / "report.json").read_text(encoding="utf-8"))["request"]
    assert shown["api_headers"] == {"X-Tenant-Key": REDACTED, "Accept-Language": REDACTED} and shown["notification_webhooks"] == [f"http://127.0.0.1:9/{REDACTED}"]


def test_a_result_forgets_its_secrets_before_it_is_stored(tmp_path) -> None:
    """Also if it was made without a browser, and in the parts that are only text."""
    request = request_with_secrets(db_url=f"sqlite:///{(tmp_path / 'runs.sqlite').as_posix()}")
    record = result("run_1", request.url, str(tmp_path / "artifacts"), findings=[finding(1, "Sign-in", actual=f"fill('{PASSWORD}') failed for {SECRETS['header']}")])
    record.request = request
    record.notes.append(f"Opened http://shop.test/?password={quote(PASSWORD, safe='')}")
    record.test_cases.append(TestCase("T-1", "Sign in", actions=[FunctionalAction("fill", "#user", value="tester@example.test"), FunctionalAction("fill", "#pw", value=PASSWORD)]))
    record.decision_events.append({"typed": [PASSWORD, {"again": f"{PASSWORD}!"}]})
    save_run(record, request.db_url)
    write_reports(record)
    assert left_behind(tmp_path) == {}
    assert request.credentials.password == PASSWORD  # the run itself still knows it
    connection = sqlite3.connect(tmp_path / "runs.sqlite")
    actions = json.loads(connection.execute("select actions_json from test_cases").fetchone()[0])
    connection.close()
    assert [action["value"] for action in actions] == [REDACTED, REDACTED]


@pytest.mark.parametrize("url", ["http://10.0.0.1/", "http://127.0.0.1:1/"], ids=["refused", "unreachable"])
def test_a_run_that_ends_early_is_in_the_history_without_its_secrets(tmp_path, url: str) -> None:
    database = f"sqlite:///{(tmp_path / 'runs.sqlite').as_posix()}"
    ended = run(request_with_secrets(url, db_url=database), str(tmp_path / "artifacts"))
    assert ended.status == "blocked" and get_run_record(ended.run_id, database)["status"] == "blocked"
    assert left_behind(tmp_path) == {}


@pytest.mark.parametrize("where", ["exploring", "storing"])
def test_an_unexpected_error_is_explained_without_the_password(tmp_path, caplog, where: str) -> None:
    broken = RuntimeError(f"locator.fill({PASSWORD}) at postgresql://qa:DB-PASSWORD@db/runs")
    target = "qa_agent.orchestration.agent.safety_check" if where == "exploring" else "qa_agent.orchestration.agent.save_run"
    with patch(target, side_effect=broken):
        ended = run(request_with_secrets("http://10.0.0.1/", db_url=f"sqlite:///{(tmp_path / 'runs.sqlite').as_posix()}"), str(tmp_path / "artifacts"))
    assert ended.status == ("error" if where == "exploring" else "blocked") and (ended.artifact_dir / "report.html").is_file()
    assert ended.run_id in caplog.text and PASSWORD not in caplog.text and "DB-PASSWORD" not in caplog.text
    assert left_behind(tmp_path) == {} and b"DB-PASSWORD" not in (ended.artifact_dir / "report.json").read_bytes()


# ----------------------------------------------------------------------
# Finding a secret
# ----------------------------------------------------------------------

@pytest.mark.parametrize("password", [PASSWORD, "schlüssel-ä+ö", "a b/c?d=e", "x'y\"z<1>", "100%~*()!", "Tr0ub4dor&3"])
def test_a_password_is_found_in_every_spelling(password: str) -> None:
    secrets = Secrets([password])
    for form in spellings(password):
        text = secrets.remove(f"before {form.decode()} after")
        assert text == f"before {REDACTED} after", form
    assert secrets.remove_from_bytes(b"\xff\xfe" + password.encode() + b"\xff") == b"\xff\xfe" + REDACTED.encode() + b"\xff"


def test_a_password_that_is_a_word_does_not_make_the_report_unreadable() -> None:
    secrets = Secrets(["demo"])
    assert secrets.remove("The demo page of the demonstration works.") == "The demo page of the demonstration works."
    for text in ('fill("demo")', "user=a&password=demo&next=1", "password=demo", "{'value': 'demo'}"):
        assert "demo" not in secrets.remove(text), text
    assert secrets.remove_from_value("demo") == REDACTED and secrets.remove_from_value("demo page") == "demo page"
    assert not Secrets() and not Secrets(["", None]) and Secrets(["x"])


def test_short_settings_are_no_tokens() -> None:
    secrets = Secrets([PASSWORD]).with_tokens(["en", "light", "", "f81d4fae7dec"])
    assert secrets.remove("en light f81d4fae7dec") == f"en light {REDACTED}" and PASSWORD not in secrets.remove(PASSWORD)


@pytest.mark.parametrize(("text", "shown"), [
    ("postgresql://qa:hunter2@db:5432/runs", f"postgresql://qa:{REDACTED}@db:5432/runs"), ("http://a.test/reset?token=abc123&lang=en", f"http://a.test/reset?token={REDACTED}&lang=en"),
    ("http://a.test/#access_token=abc123", f"http://a.test/#access_token={REDACTED}"), ("http://a.test/?user_password=x1", f"http://a.test/?user_password={REDACTED}"),
    ("http://a.test:8080/path?page=2", "http://a.test:8080/path?page=2"), ("mail me@a.test at 10:30", "mail me@a.test at 10:30"),
])
def test_secrets_in_addresses_are_recognised_by_their_form(text: str, shown: str) -> None:
    assert redact_text(text) == shown


def test_what_is_logged_about_an_error_does_not_repeat_the_password() -> None:
    try:
        try:
            raise ValueError(f"typed {PASSWORD}")
        except ValueError as cause:
            raise RuntimeError("Authorization: Basic dGVzdGVyOnB3") from cause
    except RuntimeError as error:
        text = traceback_for_log(error, Secrets([PASSWORD]))
    assert PASSWORD not in text and "dGVzdGVyOnB3" not in text and "ValueError" in text and "RuntimeError" in text


@pytest.mark.parametrize(("url", "shown"), [
    ("https://hooks.chat.example/services/T0/B0/xyz", f"https://hooks.chat.example/{REDACTED}"), ("https://user:pw@chat.example/x", f"https://chat.example/{REDACTED}"), ("https://chat.example?key=1", f"https://chat.example/{REDACTED}"),
    ("nothing useful", REDACTED), (None, REDACTED),
])
def test_only_the_host_of_a_webhook_is_shown(url: str | None, shown: str) -> None:
    assert without_path(url) == shown


def test_a_described_run_is_shown_without_its_secrets() -> None:
    described = {
        "url": "http://shop.test/", "max_pages": 3, "credentials": {"username": "tester", "password": PASSWORD}, "api_headers": {"X-A": "HEADER-1"},
        "role_accounts": [{"role": "admin", "credentials": {"username": "boss", "password": "ROLE-1"}, "api_headers": {"X-B": "HEADER-2"}}],
        "workflow_definitions": [{"name": "w", "steps": [{"action": "fill", "selector": "input[name=Password]", "value": "TYPED-1"}, {"action": "fill", "selector": "#city", "value": "Rome"}]}],
        "notification_webhooks": ["https://chat.example/HOOK-1"], "jira_webhook_url": "https://jira.example/HOOK-2",
    }
    before = json.dumps(described)
    shown = public_request(described)
    assert not re.search(r"HEADER-\d|ROLE-1|TYPED-1|HOOK-\d|Pa55|tester|boss", json.dumps(shown))
    assert set(shown) == set(described) and shown["max_pages"] == 3 and shown["workflow_definitions"][0]["steps"][1]["value"] == "Rome" and shown["role_accounts"][0]["role"] == "admin"
    assert json.dumps(described) == before  # what is kept for the next run stays complete
    assert public_request({"url": "http://a.test"}) == {"url": "http://a.test"}


# ----------------------------------------------------------------------
# Recordings
# ----------------------------------------------------------------------

def test_a_network_recording_keeps_the_requests_but_not_their_secrets(tmp_path) -> None:
    file, token = tmp_path / "chromium.har", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0abc.c2lnbmF0dXJl"
    entry = {
        "request": {"method": "POST", "url": f"http://shop.test/login?next=%2F&back={quote(PASSWORD, safe='')}", "headers": [{"name": "Cookie", "value": f"sid={SESSION}; lang=en"}, {"name": "Accept", "value": "text/html"}, {"name": "X-Role-Token", "value": SECRETS["header of a role"]}],
                    "cookies": [{"name": "sid", "value": SESSION}], "postData": {"text": f"user=a&password={quote_plus(PASSWORD)}", "params": [{"name": "password", "value": PASSWORD}]}},
        "response": {"status": 200, "headers": [{"name": "Set-Cookie", "value": f"sid={SESSION}; Path=/; HttpOnly"}], "content": {"text": json.dumps({"session": SESSION, "jwt": token, "lang": "en"})}},
    }
    file.write_text(json.dumps({"log": {"entries": [entry]}}), encoding="utf-8")
    assert clean_recording(file, request_with_secrets().secrets())
    text = file.read_text(encoding="utf-8")
    assert left_behind(tmp_path) == {} and token not in text
    kept = json.loads(text)["log"]["entries"][0]
    assert kept["request"]["method"] == "POST" and kept["request"]["url"].startswith("http://shop.test/login?next=%2F") and {"name": "Accept", "value": "text/html"} in kept["request"]["headers"]
    assert kept["response"]["status"] == 200 and json.loads(kept["response"]["content"]["text"])["lang"] == "en"


def test_a_recording_that_cannot_be_read_is_not_kept(tmp_path, caplog) -> None:
    """Nobody can say what it contains."""
    secrets = Secrets([PASSWORD])
    (tmp_path / "cut.har").write_text('{"log": {"entries": [{"text": "' + PASSWORD, encoding="utf-8")
    with ZipFile(tmp_path / "cut.zip", "w", ZIP_DEFLATED) as archive:
        archive.writestr("trace.trace", '{"type": "action"}\n{"value": "' + PASSWORD)
    for name in ("cut.har", "cut.zip", "never_written.zip"):
        assert clean_recording(tmp_path / name, secrets) is False
    assert list(tmp_path.iterdir()) == [] and PASSWORD not in caplog.text and "cut.zip" in caplog.text
