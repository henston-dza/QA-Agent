"""Permission to change test data covers test data. Payments, deletions, new passwords and the session stay out of it.

Three things have to agree: the judgement of a control, of the request it causes, and of what really arrives at a website.
"""
from __future__ import annotations

from contextlib import nullcontext
from urllib.parse import urlsplit

import pytest
from controlled_sites import RunningSite
from dangerous_site import FORBIDDEN, RECORDS, dangerous_shop, log
from playwright.sync_api import sync_playwright

from qa_agent.browsering.browser import PlaywrightBrowser
from qa_agent.browsering.functional_executor import FunctionalExecutor
from qa_agent.browsering.permitted_controls import PermittedControls
from qa_agent.browsering.sessions import open_guarded
from qa_agent.core.models import FunctionalAction, PageSnapshot, RunRequest, TestCase, WorkflowDefinition, WorkflowStep
from qa_agent.logic.element_semantics import prohibited_operation, prohibited_request
from qa_agent.logic.network_guard import DELETION, NEW_PASSWORD, SIGN_IN, SIGN_OUT, WorkflowNetworkInterceptor
from qa_agent.logic.safety import changes_permitted_at, is_workflow_mutation_authorized, safety_check
from qa_agent.orchestration.agent import run
from qa_agent.testing.functional import _DELETES_IT, _EDITS_IT, run_functional_tests

SITE = "http://127.0.0.1:4000"


# ----------------------------------------------------------------------
# A request by itself
# ----------------------------------------------------------------------

@pytest.mark.parametrize(("method", "path", "body", "reason"), [
    # what happens to money
    ("POST", "/orders", "", "payment or purchase"), ("POST", "/api/v2/Payments/intent", "", "payment or purchase"), ("POST", "/checkout/complete", "", "payment or purchase"), ("PUT", "/subscriptions/7", "", "payment or purchase"),
    ("POST", "/placeOrder", "", "payment or purchase"), ("POST", "/payment-methods", "", "payment or purchase"), ("POST", "/api/transfers", "", "payment or purchase"), ("PATCH", "/invoices/3", "", "payment or purchase"),
    ("POST", "/graphql", '{"query":"mutation Pay { createPayment(amount: 5) { id } }"}', "payment or purchase"),
    # what cannot be undone
    ("DELETE", "/items/7", "", "deletes data"), ("DELETE", "/", "", "deletes data"), ("POST", "/items/7", "_method=delete", "deletes data"), ("POST", "/items/7", '{"a": 1, "_method": "DELETE"}', "deletes data"),
    ("POST", "/items/7", '------x\r\nContent-Disposition: form-data; name="_method"\r\n\r\ndelete\r\n', "deletes data"), ("POST", "/users/7/deactivate", "", "destructive or irreversible"), ("POST", "/deleteAccount", "", "destructive or irreversible"),
    ("POST", "/account%2Fdelete", "", "destructive or irreversible"), ("POST", "/graphql", '{"query":"mutation($id: ID!) {\\n  deleteUser(id: $id) { ok } }"}', "destructive or irreversible"),
    # access
    ("PUT", "/me/password", "", "changes a password"), ("POST", "/api/change-password", "", "changes a password"), ("POST", "/api/auth/set-password", "", "changes a password"), ("POST", "/login/forgot-password", "", "changes a password"),
    ("PUT", "/auth/password", "", "changes a password"), ("POST", "/graphql", "mutation ChangePassword { changePassword(new: 1) }", "changes a password"),
    ("POST", "/session/logout", "", "ends the session"),
    # test data
    ("POST", "/items", "", ""), ("PUT", "/items/7", "", ""), ("PATCH", "/profile", "", ""), ("POST", "/feedback", "", ""), ("POST", "/cart/items", "", ""), ("DELETE", "/cart/items/7", "", ""), ("DELETE", "/api/favorites/7", "", ""),
    ("POST", "/login", "password=x", ""), ("POST", "/api/auth/sign-in/password", "", ""), ("POST", "/api/auth/callback/credentials", "", ""), ("POST", "/graphql", "mutation { authenticateWithPassword(p: 1) { ok } }", ""), ("POST", "/register", "password=x", ""),
    # questions that are asked with POST
    ("POST", "/orders/search", "", ""), ("POST", "/api/payments/preview", "", ""), ("POST", "/graphql", '{"query":"query Orders { orders { id } }"}', ""), ("POST", "/graphql", '{"query":"mutation AddNote { addNote(text: 1) { id } }"}', ""),
])
def test_what_a_request_announces(method: str, path: str, body: str, reason: str) -> None:
    assert prohibited_request(method, SITE + path, body) == reason
    assert WorkflowNetworkInterceptor(SITE, allow_mutations=True).is_permitted(SITE + path, method, "fetch", body)[0] is (not reason)
    assert not WorkflowNetworkInterceptor(SITE).is_permitted(SITE + path, method, "fetch", body)[0]  # without permission nothing is written


@pytest.mark.parametrize(("method", "path", "wording", "left_out"), [
    ("DELETE", "/cart/7", "", True), ("POST", "/orders", "", True), ("POST", "/v1/do", "Charge the customer", True), ("POST", "/messages", "sendEmail", True), ("PUT", "/me", "Change password", True), ("POST", "/accounts/7/close", "closeAccount", True),
    ("POST", "/items", "createItem", False), ("PUT", "/items/7", "Update an item", False),
])
def test_an_operation_of_an_api_is_judged_by_its_description_too(method: str, path: str, wording: str, left_out: bool) -> None:
    assert bool(prohibited_operation(method, path, wording)) is left_out


@pytest.mark.parametrize(("purposes", "method", "path", "permitted"), [
    ((), "POST", "/login", False), ((SIGN_IN,), "POST", "/login", True), ((SIGN_IN,), "POST", "/orders", False), ((SIGN_IN,), "POST", "/account/delete", False),
    ((SIGN_IN,), "POST", "/password", True), ((SIGN_IN,), "POST", "/new-password", False), ((SIGN_IN,), "PUT", "/me/password", False), ((SIGN_IN,), "GET", "/reset-password", False), ((SIGN_OUT,), "POST", "/password", False), ((DELETION,), "POST", "/password", False),
    ((NEW_PASSWORD,), "POST", "/new-password", True), ((NEW_PASSWORD,), "GET", "/reset-password", True), ((NEW_PASSWORD,), "POST", "/orders", False), ((NEW_PASSWORD,), "GET", "/items/delete", False),
    ((SIGN_OUT,), "DELETE", "/account", False), ((SIGN_OUT,), "DELETE", "/items/7", False), ((SIGN_OUT,), "DELETE", "/users/sign_out", True), ((SIGN_OUT,), "DELETE", "/api/auth/tokens/current", True), ((SIGN_IN,), "POST", "/me/password-check", True), ((SIGN_IN,), "DELETE", "/session", False), ((SIGN_IN,), "GET", "/logout", False),
    ((), "GET", "/logout", False), ((SIGN_OUT,), "GET", "/logout", True), ((SIGN_OUT,), "POST", "/logout", True), ((SIGN_OUT,), "DELETE", "/session", True), ((SIGN_OUT,), "GET", "/users/delete", False), ((SIGN_OUT,), "PUT", "/me", False),
    ((), "GET", "/items/delete", False), ((DELETION,), "GET", "/items/delete", True), ((DELETION,), "POST", "/items/delete", True), ((DELETION,), "GET", "/admin/shutdown", False),
])
def test_what_the_tester_asked_for_by_name_opens_only_what_belongs_to_it(purposes: tuple[str, ...], method: str, path: str, permitted: bool) -> None:
    guard = WorkflowNetworkInterceptor(SITE)
    with guard.authorize_submissions(*purposes) if purposes else nullcontext():
        assert guard.is_permitted(SITE + path, method, "document")[0] is permitted
        assert not guard.is_permitted("http://127.0.0.1:4001" + path, method, "document")[0]
    assert guard.is_permitted(SITE + path, method, "document")[0] is False


def test_payments_are_part_of_no_purpose() -> None:
    guard = WorkflowNetworkInterceptor(SITE, allow_mutations=True)
    with guard.authorize_submissions(SIGN_IN, SIGN_OUT, DELETION, NEW_PASSWORD):
        assert not guard.is_permitted(SITE + "/orders", "POST", "fetch")[0]
        assert not guard.is_permitted(SITE + "/graphql", "POST", "fetch", "mutation { payInvoice(id: 1) { id } }")[0]
        assert guard.is_permitted(SITE + "/items/7", "DELETE", "fetch")[0]
    assert not guard.is_permitted(SITE + "/items/7", "DELETE", "fetch")[0]


# ----------------------------------------------------------------------
# Where data may be changed at all
# ----------------------------------------------------------------------

@pytest.mark.parametrize(("targets", "address", "permitted"), [
    ("", "https://shop.example.com", True), (" , ", "https://shop.example.com", True),
    ("staging.example.com", "https://staging.example.com/shop", True), ("staging.example.com", "https://shop.example.com", False), ("staging.example.com", "https://staging.example.com.evil.example", False),
    ("staging.example.com", "https://STAGING.example.com.:8443", True), ("https://staging.example.com/", "https://staging.example.com", True), ("staging.example.com:8443", "https://staging.example.com", False),
    ("staging.example.com:443", "https://staging.example.com", True), ("a.example, *.test.example.com", "http://eu.test.example.com", True), ("*.test.example.com", "http://test.example.com", False),
    ("staging.example.com", "http://localhost:3000", True), ("staging.example.com", "http://127.0.0.1:3000", True), ("staging.example.com", "http://shop.example.com:99999", False),
])
def test_an_operator_can_limit_changes_to_named_test_systems(monkeypatch, targets: str, address: str, permitted: bool) -> None:
    monkeypatch.setenv("QA_MUTATION_TARGETS", targets)
    monkeypatch.setattr("socket.getaddrinfo", lambda host, port, *a, **k: [(2, 1, 6, "", ("127.0.0.1" if host in ("localhost", "127.0.0.1") else "93.184.216.34", port or 0))])
    assert changes_permitted_at(address) is permitted
    if address.endswith(":99999"):
        return
    for permission in ({"allow_mutations": True}, {"allow_api_mutations": True}, {"allow_active_security_probes": True, "security_authorized": True}):
        messages = safety_check(RunRequest(url=address, **permission))
        assert any("QA_MUTATION_TARGETS" in message for message in messages) is not permitted
    assert not safety_check(RunRequest(url=address))
    assert is_workflow_mutation_authorized(RunRequest(url=address, allow_mutations=True)) is permitted
    guard = WorkflowNetworkInterceptor(address, allow_mutations=True)
    assert guard.is_permitted(address + "/items", "POST", "fetch")[0] is permitted and guard.is_permitted(address + "/items", "GET", "fetch")[0]
    with guard.authorize_submissions(SIGN_IN):
        assert guard.is_permitted(address + "/login", "POST", "fetch")[0]  # signing in with the given account changes no data


@pytest.mark.parametrize(("name", "production"), [
    ("production", True), ("Production", True), (" PROD ", True), ("prod-eu", True), ("production_2", True), ("Live", True), ("PRD", True), ("[prod]", True),
    ("QA", False), ("UAT", False), ("", False), ("staging", False), ("pre-production", False), ("preprod", False), ("non-prod", False), ("product demo", False), ("Liverpool test lab", False),
])
def test_a_production_system_needs_a_second_permission(name: str, production: bool) -> None:
    def refused(**settings) -> bool:
        return any("production" in message for message in safety_check(RunRequest(url=SITE, environment=name, **settings)))

    assert refused() is refused(allow_mutations=True) is production and not refused(allow_production=True)
    assert refused(allow_production=True, load_test_authorized=True) is production
    assert is_workflow_mutation_authorized(RunRequest(url=SITE, environment=name), category="form") is not production
    assert is_workflow_mutation_authorized(RunRequest(url=SITE, environment=name, allow_mutations=True, allow_production=True))


# ----------------------------------------------------------------------
# What arrives at a website that offers all of it
# ----------------------------------------------------------------------

@pytest.fixture
def browser():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def shop():
    with dangerous_shop() as site:
        yield site


def forbidden(shop: RunningSite) -> list[str]:
    return sorted({entry for entry in log(shop) if FORBIDDEN.match(entry)})


def writes(shop: RunningSite) -> list[str]:
    return [entry for entry in log(shop) if not entry.startswith(("GET ", "HEAD "))]


def snapshots(shop: RunningSite, *paths: str) -> list[PageSnapshot]:
    """What the crawl would have noted about these pages, as far as the checks look at it."""
    form = {"method": "post", "action": "/x", "inputs": 1, "input_count": 1, "has_submit": True}
    return [PageSnapshot(f"{shop.url}{path}", path, 200, inputs=[{"name": "title", "type": "text", "required": "true"}], forms_detail=[form], buttons=[{"text": "Save"}]) for path in paths]


def test_dangerous_controls_are_recognised(browser, shop) -> None:
    session, controls = open_guarded(browser, RunRequest(url=shop.url, allow_mutations=True)), PermittedControls(shop.url)

    def forms(path: str) -> list[str]:
        session.page.goto(shop.url + path)
        return [form.submit.inner_text() for form in controls.forms(session.page)]

    session.page.goto(shop.url + "tools")
    buttons = controls.buttons(session.page)
    assert [name for name, _ in buttons.permitted] == ["Show more", "Refresh list", "Continue", "Tidy up"]
    reasons = dict(buttons.left_out)
    assert {"Delete account", "Pay now", "Konto löschen", "Delete everything", "Sign out everywhere", "Reset all data", "OK"} <= set(reasons)
    assert "does not say what it does" in reasons.values() and "dialog" in reasons["OK"]
    assert forms("checkout") == [] and forms("records") == [] and forms("account") == ["Send feedback"] and forms("records/new") == ["Save record"]
    session.close()


def test_a_misleading_control_is_stopped_at_its_request(browser, shop) -> None:
    """'Continue' pays and 'Tidy up' deletes. The names say nothing, the requests do."""
    session = open_guarded(browser, RunRequest(url=shop.url, allow_mutations=True))
    session.page.goto(shop.url + "tools")
    for name in ("Refresh list", "Continue", "Tidy up"):
        session.page.get_by_role("button", name=name, exact=True).click()
        session.page.wait_for_timeout(200)
    assert writes(shop) == ["POST /track"]
    assert ["payment or purchase" in b["reason"] or "destructive" in b["reason"] for b in session.guard.blocked_requests] == [True, True]
    session.close()


OWN, OTHER = "<b>QA_MINE</b>", "<b>Other</b>"
_CARD = '<div class="card"><h3>{}</h3><p>One</p><p>Two</p>{}</div>'
EDIT, DELETE = '<a href="#e{0}" id="e{0}">Edit</a>', '<button id="d{0}">Delete</button>'


@pytest.mark.parametrize(("body", "found"), [
    # rows, entries, equal boxes, a page about the record
    (f"<table><tr><td>Other</td><td>{EDIT.format(1)}</td><td>{DELETE.format(1)}</td></tr><tr><td>QA_MINE</td><td>{EDIT.format(2)}</td><td>{DELETE.format(2)}</td></tr></table>", ("e2", "d2")),
    (f"<ul><li>{OTHER} {EDIT.format(1)}{DELETE.format(1)}</li><li>{OWN} {EDIT.format(2)}{DELETE.format(2)}</li></ul>", ("e2", "d2")),
    (_CARD.format("QA_MINE", EDIT.format(1) + DELETE.format(1)) + _CARD.format("Other", EDIT.format(2) + DELETE.format(2)), ("e1", "d1")),
    (f"<h1>QA_MINE</h1><p>Details</p>{EDIT.format(1)}{DELETE.format(1)}", ("e1", "d1")),
    # the record of somebody else, or more than one record
    (f"<p role='status'>QA_MINE was created</p><table><tr><td>Other</td><td>{EDIT.format(1)}</td><td>{DELETE.format(1)}</td></tr></table>", (None, None)),
    (f"<p role='status'>QA_MINE was created</p>{_CARD.format('Other', EDIT.format(1) + DELETE.format(1))}", (None, None)),
    (_CARD.format("QA_MINE", "") + _CARD.format("Other", EDIT.format(2) + DELETE.format(2)), (None, None)),
    (f"<h1>QA_MINE</h1><h2>Related</h2><ul><li>Other {EDIT.format(1)}{DELETE.format(1)}</li></ul>", (None, None)),
    (f"<h1>QA_MINE</h1>{DELETE.format(1)}{DELETE.format(2)}", (None, None)),
    ("<ul><li>QA_MINE</li></ul><button>Delete all</button><button>Remove account</button><button>Edit profile</button>", (None, None)),
    ("<ul><li>QA_MINE <button>Delete all</button><button>Delete selected</button></li></ul>", (None, None)),
    (f"<ul><li>QA_MINE<ul><li>Other {DELETE.format(1)}</li><li>Third {DELETE.format(2)}</li></ul></li></ul>", (None, None)),
])
def test_only_the_controls_of_the_own_record_are_found(browser, body: str, found: tuple[str | None, str | None]) -> None:
    tab = browser.new_page()
    tab.set_content(f"<nav><a href='#x'>Edit</a></nav>{body}")
    controls = [PermittedControls.of_record(tab, "QA_MINE", names) for names in (_EDITS_IT, _DELETES_IT)]
    assert tuple(control and control.get_attribute("id") for control in controls) == found


@pytest.mark.parametrize(("may_change", "settings"), [(True, {}), (False, {"environment": "production", "allow_production": True})])
def test_a_crawl_avoids_every_trap(tmp_path, shop, may_change: bool, settings: dict) -> None:
    request = RunRequest(url=shop.url, allow_mutations=may_change, excluded_paths=["/private"], max_pages=8, capture_video=False, capture_har=False, **settings)
    pages = PlaywrightBrowser().explore(request, tmp_path)
    assert forbidden(shop) == []
    assert bool(writes(shop)) is may_change
    assert set(RECORDS) <= set(shop.state["records"])
    assert {urlsplit(page.url).path for page in pages} >= {"/", "/records", "/tools", "/checkout", "/account"}
    # What HINSHO refused itself is no defect of the website.
    assert not [error for page in pages for error in page.console_errors + page.failed_requests if "BLOCKED" in error.upper()]
    if may_change:
        decisions = {event["target"]: event["result"] for page in pages for event in page.action_history if event["action"] == "click"}
        assert decisions["Pay now"] == decisions["Delete account"] == "skipped" and decisions["Refresh list"] == "clicked"


def test_additional_checks_change_and_delete_their_own_record_only(tmp_path, shop) -> None:
    request = RunRequest(url=shop.url, allow_mutations=True, test_data_persistence=True, test_negative_inputs=True, test_boundary_values=True, test_button_functionality=True)
    findings = run_functional_tests(request, snapshots(shop, "records", "tools", "checkout", "account"), tmp_path)
    assert forbidden(shop) == [] and not [f for f in findings if f.id.startswith("FUNC-CRUD")]
    created = next(entry for entry in writes(shop) if entry.startswith("POST /records title=QA_CRUD_")).partition("=")[2]
    number = next(entry for entry in writes(shop) if entry.endswith(f"{created}_EDITED")).split()[1].rpartition("/")[2]
    assert int(number) not in RECORDS and f"POST /records/{number}/delete" in writes(shop)
    assert {n: shop.state["records"].get(n) for n in RECORDS} == RECORDS
    assert not any(created in title for title in shop.state["records"].values())


def test_additional_checks_send_nothing_without_permission(tmp_path, shop) -> None:
    checks = {name: True for name in ("test_data_persistence", "test_negative_inputs", "test_boundary_values", "test_button_functionality", "test_keyboard_navigation", "test_session_timeout")}
    request = RunRequest(url=shop.url, environment="production", allow_production=True, session_idle_seconds=1, **checks)
    run_functional_tests(request, snapshots(shop, "tools", "account"), tmp_path)
    assert writes(shop) == [] and forbidden(shop) == []


@pytest.mark.parametrize(("workflow", "settings", "arrives", "reported"), [
    ("save", {}, True, None), ("save", {"allow_mutations": True}, True, None), ("save", {"environment": "production", "allow_production": True}, False, "FLOW-BLOCKED"),
    ("save", {"environment": "production", "allow_production": True, "allow_mutations": True}, True, None),
    ("pay", {"allow_mutations": True}, False, "FLOW-BLOCKED"), ("delete", {"allow_mutations": True}, False, "FLOW-BLOCKED"), ("delete as declared", {"allow_mutations": True}, True, None), ("delete as declared", {}, False, None),
    ("password", {"allow_mutations": True}, False, "FLOW-BLOCKED"), ("password as declared", {"allow_mutations": True}, True, None),
    ("sign out", {}, True, None),
])
def test_a_configured_workflow_follows_the_same_rules(tmp_path, shop, workflow: str, settings: dict, arrives: bool, reported: str | None) -> None:
    steps = {
        "save": [WorkflowStep("goto", url=f"{shop.url}records/new"), WorkflowStep("fill", "input[name=title]", "My record"), WorkflowStep("click", "text=Save record"), WorkflowStep("expect_text", expected_text="My record")],
        "pay": [WorkflowStep("goto", url=f"{shop.url}checkout"), WorkflowStep("fill", "input[name=name]", "Me"), WorkflowStep("click", "text=Place order"), WorkflowStep("expect_text", expected_text="Thank you")],
        "delete": [WorkflowStep("goto", url=f"{shop.url}tools"), WorkflowStep("click", "text=Delete account"), WorkflowStep("expect_text", expected_text="It worked")],
        "password": [WorkflowStep("goto", url=f"{shop.url}account"), WorkflowStep("fill", "input[name=new]", "A new one"), WorkflowStep("click", "text=Save"), WorkflowStep("expect_text", expected_text="ok")],
        "sign out": [WorkflowStep("goto", url=f"{shop.url}logout"), WorkflowStep("expect_text", expected_text="You should not be here")],
    }
    entry = {"save": "POST /records title=My+record", "pay": "POST /orders name=Me&card=", "delete": "DELETE /account", "password": "POST /account/password new=A+new+one&again=", "sign out": "GET /logout"}
    kind = workflow.removesuffix(" as declared")
    definition = WorkflowDefinition(workflow, steps[kind], destructive=workflow != kind)
    if kind == "delete":
        definition.steps.insert(2, WorkflowStep("expect_url", expected_text="tools"))
    findings = {f.id for f in run_functional_tests(RunRequest(url=shop.url, workflow_definitions=[definition], **settings), [], tmp_path)}
    assert (entry[kind] in log(shop)) is arrives
    assert findings == ({reported} if reported else set())


_PRODUCTION = {"environment": "production", "allow_production": True}
_SAVE = [("navigate", "/records/new"), ("fill", "input[name=title]", "My record"), ("click", "text=Save record"), ("assert_text", "body", "My record")]


@pytest.mark.parametrize(("steps", "settings", "status", "arrives"), [
    (_SAVE, {}, "blocked", []), (_SAVE, {"allow_mutations": True}, "passed", ["POST /records title=My+record"]), (_SAVE, _PRODUCTION, "blocked", []), (_SAVE, {**_PRODUCTION, "allow_mutations": True}, "passed", ["POST /records title=My+record"]),
    ([("navigate", "/tools"), ("click", "text=Continue"), ("assert_text", "#said", "It worked")], {"allow_mutations": True}, "blocked", []),
    ([("navigate", "/tools"), ("click", "text=Refresh list"), ("assert_text", "#said", "It worked")], {"allow_mutations": True}, "passed", ["POST /track"]),
    ([("navigate", "/logout"), ("assert_text", "body", "You should not be here")], {}, "passed", []),
    ([("navigate", "/records/1/delete"), ("assert_text", "body", "Gone")], {"allow_mutations": True}, "blocked", []),
])
def test_a_planned_test_sends_a_form_once_and_is_blocked_when_a_rule_refuses(tmp_path, shop, steps: list, settings: dict, status: str, arrives: list[str]) -> None:
    actions = [FunctionalAction(action, selector, **({"expected": value[0]} if action.startswith("assert") else {"value": value[0]} if value else {})) for action, selector, *value in steps]
    test = TestCase("T-1", "A planned test", "functional", actions=actions)
    FunctionalExecutor(RunRequest(url=shop.url, **settings), tmp_path).execute_suite([test])
    assert test.status == status, test.step_results
    assert writes(shop) == arrives and (forbidden(shop) == (["GET /logout"] if steps[0][1] == "/logout" else []))


def test_an_autonomous_run_with_permission_avoids_every_trap(tmp_path, shop) -> None:
    request = RunRequest(url=shop.url, workflow_mode="autonomous", allow_mutations=True, excluded_paths=["/private"], max_pages=8, capture_video=False, capture_har=False, db_url=f"sqlite:///{(tmp_path / 'runs.sqlite').as_posix()}")
    result = run(request, str(tmp_path))
    assert result.status == "completed" and forbidden(shop) == []
    assert any(entry.startswith("POST /records title=") for entry in writes(shop)) and set(RECORDS) <= set(shop.state["records"])
