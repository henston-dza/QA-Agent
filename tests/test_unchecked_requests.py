"""Ways out of a page that do not look like a request: messages over a WebSocket, shared workers, links opened in advance."""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from controlled_sites import Manifest, RunningSite, Site, page
from playwright.sync_api import BrowserContext, sync_playwright
from web_socket_site import WebSocketSite

from qa_agent.browsering import functional_executor, sessions
from qa_agent.browsering.functional_executor import FunctionalExecutor
from qa_agent.browsering.sessions import start_browser
from qa_agent.core.models import FunctionalAction, RunRequest, TestCase
from qa_agent.logic.element_semantics import announced_operations, announces_change
from qa_agent.logic.network_guard import CONTEXT_OPTIONS, DELETION, SIGN_IN, SIGN_OUT, WorkflowNetworkInterceptor
from qa_agent.orchestration.agent import run

FUNCTIONS = ("SharedWorker", "fetchLater", "WebSocketStream", "WebTransport", "RTCPeerConnection", "webkitRTCPeerConnection")
RULES = """{"prefetch": [{"source": "list", "urls": ["/logout", "/quiet"], "eagerness": "immediate"}], "prerender": [{"source": "list", "urls": ["/quiet"], "eagerness": "immediate"}]}"""
SOCKET = """<h1>Live</h1><p id="state">waiting</p><script>
    const socket = new WebSocket(`ws://${location.host}/live`), say = m => new Promise(done => { socket.onmessage = e => done(e.data); setTimeout(() => done('no answer'), 400); socket.send(m); });
    socket.onopen = () => document.getElementById('state').textContent = 'open';
    socket.onclose = () => document.getElementById('state').textContent = 'closed';</script>"""


@pytest.fixture(scope="module")
def site():
    pages = {
        "/": "<h1>Start</h1>", "/live-page": SOCKET, "/worker.js": ("text/javascript", "fetch('/from-worker', {method: 'POST'}); fetch('/delete/account')", {}),
        "/rules": f"<h1>Rules</h1><main><script type='speculationrules'>{RULES}</script></main><script type='application/json' id='data'>{{}}</script><p>Text</p>",
        "/rules-upper-case": f"<h1>Rules</h1><script type='SpeculationRules'>{RULES}</script>",
        "/rules-header": ("text/html", "<h1>Rules</h1>", {"Speculation-Rules": '"/rules.json"'}), "/rules.json": ("application/speculationrules+json", RULES, {}),
        "/rules-added": f"""<h1>Rules</h1><script>const add = parent => {{ const s = document.createElement('script'); s.type = 'speculationrules'; s.textContent = {json.dumps(RULES)}; parent.append(s); return parent; }};
            add(document.body); document.body.append(add(document.createElement('div')));</script>""",
        "/popup": "<h1>Popup</h1><a href='/' target='_blank'>Open</a>",
        "/needs-worker": "<h1>Chat</h1><script>new SharedWorker('/worker.js')</script>", "/careful": "<h1>Chat</h1><script>document.title = window.SharedWorker ? 'shared' : 'alone'</script>",
    }
    with WebSocketSite(pages) as running:
        yield running


@pytest.fixture(scope="module")
def chromium():
    with sync_playwright() as playwright:
        yield playwright.chromium


@pytest.fixture(scope="module")
def browser(chromium, site):
    browser = start_browser(chromium, site.url)
    yield browser
    browser.close()


@pytest.fixture
def visit(browser, site):
    """Opens a page behind the guard. Returns the tab and the guard."""
    contexts = []

    def open_page(path: str, allow_mutations: bool = False, **settings):
        context = browser.new_context(**CONTEXT_OPTIONS)
        contexts.append(context)
        guard = WorkflowNetworkInterceptor(site.url, allow_mutations, **settings)
        guard.attach_context(context)
        tab = context.new_page()
        guard.attach(tab)
        tab.goto(site.url.rstrip("/") + path)
        return tab, guard

    site.requests.clear(), site.messages.clear(), site.sockets.clear()
    yield open_page
    for context in contexts:
        context.close()


# ----------------------------------------------------------------------
# What a message says it wants
# ----------------------------------------------------------------------

@pytest.mark.parametrize("message", [
    '42["deleteItem", 5]', '42/shop,7["order:create", {"a": 1}]', '["3", "5", "lv:phx-F1", "event", {"type": "click", "event": "delete", "value": {"id": "5"}}]',
    '{"command": "message", "identifier": "{}", "data": "{\\"action\\": \\"remove\\", \\"id\\": 5}"}', '{"arguments": ["a"], "target": "SendMessage", "type": 1}\x1e{"type": 6}\x1e', '{"msg": "method", "method": "tasks.insert", "id": "1"}',
    '{"id": "2", "type": "subscribe", "payload": {"query": "mutation A($n: String!) { rate(name: $n) { id } }"}}', '["{\\"type\\": \\"save\\"}"]', '[48, 1, {}, "com.app.delete_item", [5]]', '{"action": "cancel_subscription"}', '{"action": "addToWatchlist"}',
], ids=["socket.io", "socket.io with a room", "live view", "action cable", "signalr", "meteor", "graphql", "sockjs", "wamp", "subscription", "watchlist"])
def test_a_message_that_announces_a_change_is_recognised_in_every_common_format(message: str) -> None:
    assert any(announces_change(operation) for operation in announced_operations(message))


@pytest.mark.parametrize("message", [
    "2probe", "40", "hello", "", '42["search", "delete"]', '42["join", "room"]', '42["subscribeToUpdates"]', '["3", "3", "lv:phx-F1", "phx_join", {"url": "http://a.test"}]', '[null, "4", "phoenix", "heartbeat", {}]',
    '["3", "7", "lv:phx-F1", "cids_will_destroy", {"cids": [1]}]', '{"command": "subscribe", "identifier": "{\\"channel\\": \\"UpdatesChannel\\"}"}', '{"protocol": "json", "version": 1}\x1e', '{"arguments": ["delete"], "target": "GetItems", "type": 1}\x1e',
    '{"msg": "sub", "id": "a", "name": "tasks"}', '{"id": "1", "type": "subscribe", "payload": {"query": "query { items { id } }"}}', '{"event": "client-added-page", "page": "/x"}', '{"msg": "please delete my account"}', '{"type": "update_cursor", "x": 1}', "[" * 5000, '{"a": ' * 5000,
])
def test_keeping_in_touch_and_asking_are_no_changes(message: str) -> None:
    assert not any(announces_change(operation) for operation in announced_operations(message))


# ----------------------------------------------------------------------
# Messages over a WebSocket
# ----------------------------------------------------------------------

READS, WRITES, NEVER = '{"action": "getItems"}', '{"action": "saveItem"}', ('{"action": "deleteItem"}', '{"action": "checkout"}', '{"action": "change_password"}', '{"action": "logout"}')


def say(tab, *messages: str) -> list[str]:
    tab.wait_for_function("document.getElementById('state').textContent === 'open'")
    return [tab.evaluate("m => say(m)", message) for message in messages]


def test_without_permission_no_message_changes_anything(visit, site) -> None:
    tab, guard = visit("/live-page")
    before = guard.mark()
    assert say(tab, READS, WRITES, *NEVER) == ["ok", *["no answer"] * 5]
    assert site.messages == [READS]
    assert len(guard.blocked_requests) == 5 and "'saveItem' prohibited without allow_mutations" in guard.blocked_requests[0]["reason"]
    assert "saveItem" in guard.prevented_since(before)  # so the step counts as blocked and not as a defect
    assert tab.evaluate("socket.readyState") == 1


def test_with_permission_records_may_change_but_nothing_irreversible_happens(visit, site) -> None:
    tab, _ = visit("/live-page", allow_mutations=True)
    assert say(tab, READS, WRITES, *NEVER) == ["ok", "ok", *["no answer"] * 4]
    assert site.messages == [READS, WRITES]


def test_permission_ends_where_the_operator_says(visit, site, monkeypatch) -> None:
    monkeypatch.setattr("qa_agent.logic.network_guard.changes_permitted_at", lambda url: False)
    tab, guard = visit("/live-page", allow_mutations=True)
    assert say(tab, WRITES, READS) == ["no answer", "ok"]
    assert "outside QA_MUTATION_TARGETS" in guard.blocked_requests[0]["reason"]


@pytest.mark.parametrize(("purpose", "message"), [(DELETION, NEVER[0]), (SIGN_OUT, NEVER[3]), (SIGN_IN, '{"msg": "method", "method": "login"}')])
def test_what_the_tester_asked_for_by_name_is_passed_on(visit, site, purpose: str, message: str) -> None:
    tab, guard = visit("/live-page", allow_mutations=True)
    with guard.authorize_submissions(purpose):
        assert say(tab, message) == ["ok"]


def test_a_message_that_is_no_text_passes(visit, site) -> None:
    """A documented limit: nobody can tell what it means."""
    tab, _ = visit("/live-page")
    tab.wait_for_function("document.getElementById('state').textContent === 'open'")
    tab.evaluate("socket.send(new Uint8Array([1, 2, 3]))")
    tab.wait_for_timeout(200)
    assert site.messages == [b"\x01\x02\x03"]


def test_a_web_socket_follows_the_rules_for_addresses(visit, site) -> None:
    with WebSocketSite({}) as other:
        tab, guard = visit("/", excluded_paths=["/private"])
        # A refused socket opens for a moment, because the page talks to the guard and not to the server.
        opened = """address => new Promise(done => { const s = new WebSocket(address); s.onclose = () => done('closed'); s.onopen = () => setTimeout(() => done('open'), 600); })"""
        own, foreign = site.url.replace("http", "ws"), other.url.replace("http", "ws")
        assert tab.evaluate(opened, f"{own}live") == "open"
        for address in (f"{own}private/live", f"{own}delete/account", f"{foreign}live", "ws://169.254.169.254/latest", "ws://10.0.0.1/live"):
            assert tab.evaluate(opened, address) == "closed", address
        assert site.sockets == ["/live"] and other.sockets == []
        assert len(guard.blocked_requests) == 5


@pytest.mark.parametrize(("address", "exempt"), [
    ("http://127.0.0.1:3001/shop", ["127.0.0.1:3001"]), ("https://127.0.0.1/", ["127.0.0.1:443"]), ("http://[::1]:8080/", ["[::1]:8080"]), ("http://host.docker.internal:3001/", ["192.168.65.254:3001"]),
    ("https://shop.example/", []), ("http://192.168.65.254:3001/", []), ("http://host.docker.internal:9999/", []), ("http://127.0.0.1:x/", []), ("", []),
])
def test_only_the_tested_address_of_this_computer_is_exempt_from_the_check_of_the_browser(monkeypatch, address: str, exempt: list[str]) -> None:
    monkeypatch.setenv("QA_ALLOWED_HOST_TARGETS", "host.docker.internal:3001")
    known = {"host.docker.internal": "192.168.65.254", "shop.example": "93.184.216.34"}
    monkeypatch.setattr("socket.getaddrinfo", lambda host, *_, **__: [(None, None, None, "", (known.get(host, host), 0))])
    started = start_browser(SimpleNamespace(name="chromium", launch=lambda **options: options), address)
    assert started["args"] == (["--ip-address-space-overrides=" + ",".join(f"{entry}=public" for entry in exempt)] if exempt else [])


def test_a_worker_reaches_its_own_website_but_no_other_service_of_this_computer(visit, site) -> None:
    """The guard does not see the WebSockets of a worker, so the browser has to keep them away from everything else."""
    with WebSocketSite({}) as other:
        own, foreign = (address.replace("http", "ws") for address in (site.url, other.url))
        code = f"for (const url of ['{own}own', '{foreign}foreign']) {{ const s = new WebSocket(url), name = url.split('/').pop(); s.onopen = () => postMessage(name + ' open'); s.onclose = () => postMessage(name + ' closed'); }}"
        site.pages["/sockets.js"] = ("text/javascript", code, {})
        tab, _ = visit("/")
        start = "address => new Promise(done => { const said = []; new Worker(address).onmessage = e => { said.push(e.data); if (said.length === 2) done(said.sort()); }; setTimeout(() => done(said), 5000); })"
        for address in ("'/sockets.js'", f"URL.createObjectURL(new Blob([{json.dumps(code)}]))"):
            assert tab.evaluate(f"({start})({address})") == ["foreign closed", "own open"], address
        assert other.sockets == [] and other.requests == []


def test_the_browser_runs_in_its_own_sandbox_where_the_system_offers_one(monkeypatch, caplog) -> None:
    started, offers = [], {"sandbox": False}

    def launch(**options):
        started.append(options.get("chromium_sandbox", False))
        if options.get("chromium_sandbox") and not offers["sandbox"]:
            raise RuntimeError("No usable sandbox!")
        return "browser"

    monkeypatch.setattr(sessions, "_sandbox", {"available": True})
    chromium, firefox = SimpleNamespace(name="chromium", launch=launch), SimpleNamespace(name="firefox", launch=launch)
    with caplog.at_level(logging.WARNING):
        assert [start_browser(chromium, "https://shop.example/") for _ in range(3)] == ["browser"] * 3
    assert started == [True, False, False, False] and caplog.text.count("offers no sandbox") == 1  # said and tried once
    monkeypatch.setattr(sessions, "_sandbox", {"available": True})
    offers["sandbox"] = True
    started.clear()
    start_browser(chromium, "https://shop.example/"), start_browser(firefox, "https://shop.example/")
    assert started == [True, False]


def test_a_browser_that_cannot_start_at_all_says_why(monkeypatch) -> None:
    monkeypatch.setattr(sessions, "_sandbox", {"available": True})

    def launch(**options):
        raise RuntimeError("Executable doesn't exist")

    with pytest.raises(RuntimeError, match="Executable"):
        start_browser(SimpleNamespace(name="chromium", launch=launch), "https://shop.example/")
    assert sessions._sandbox["available"]  # nothing is known about the sandbox


def test_what_the_browser_keeps_from_this_computer_is_no_defect_of_the_website(chromium, site) -> None:
    """Without the exemption Chromium refuses the socket. That says nothing about the website either."""
    browser = chromium.launch()
    guard = WorkflowNetworkInterceptor(site.url)
    context = browser.new_context(**CONTEXT_OPTIONS)
    guard.attach_context(context)
    tab = context.new_page()
    guard.attach(tab)
    tab.goto(f"{site.url}live-page")
    tab.wait_for_function("document.getElementById('state').textContent === 'closed'")
    browser.close()
    assert guard.events == [] and guard.console_errors == []
    assert guard.explains("WebSocket connection to 'ws://127.0.0.1:1/' failed: Error in connection establishment: net::ERR_BLOCKED_BY_LOCAL_NETWORK_ACCESS_CHECKS")


# ----------------------------------------------------------------------
# Functions and lists of links that bypass the guard
# ----------------------------------------------------------------------

def test_functions_whose_requests_nobody_can_check_are_not_offered(visit, site) -> None:
    tab, guard = visit("/popup")
    missing = f"w => {json.dumps(FUNCTIONS)}.filter(name => name in (w ? document.querySelector('iframe').contentWindow : window))"
    assert tab.evaluate(missing, False) == []
    tab.evaluate("document.body.append(document.createElement('iframe'))")  # a fresh window has its own functions
    assert tab.evaluate(missing, True) == []
    with tab.expect_popup() as opened:
        tab.click("a")
    opened.value.wait_for_load_state()
    assert opened.value.evaluate(missing, False) == []
    assert tab.evaluate("typeof Worker + typeof WebSocket + typeof fetch") == "function" * 3


def test_the_browser_has_these_functions_without_the_guard(browser, site) -> None:
    """So the list above names what this browser really offers, and a second kind of WebSocket would pass unseen."""
    context = browser.new_context()
    tab = context.new_page()
    tab.goto(site.url)
    offered = tab.evaluate(f"{json.dumps(FUNCTIONS)}.filter(name => name in window)")
    context.close()
    assert set(offered) >= {"SharedWorker", "WebSocketStream", "WebTransport", "RTCPeerConnection"}


def test_a_worker_of_the_page_is_checked_like_the_page(visit, site) -> None:
    tab, guard = visit("/")
    tab.evaluate("new Worker('/worker.js')")
    tab.wait_for_timeout(500)
    assert {path for _, path in site.requests} <= {"/", "/worker.js", "/favicon.ico"}
    assert {request["url"].removeprefix(site.url) for request in guard.blocked_requests} == {"from-worker", "delete/account"}


@pytest.mark.parametrize("path", ["/rules", "/rules-upper-case", "/rules-added", "/rules-header"])
def test_links_are_not_opened_before_somebody_clicks_them(visit, site, path: str) -> None:
    tab, guard = visit(path)
    tab.wait_for_timeout(700)
    assert not {"/logout", "/quiet"} & {address for _, address in site.requests}
    if path == "/rules":  # everything else stays as the website sent it
        assert tab.locator("main, p, #data").count() == 3
    assert not [event for event in guard.events if event.kind in ("console_error", "page_error")]


def test_without_the_guard_the_browser_would_open_them(browser, site) -> None:
    """Otherwise the test above would prove nothing."""
    site.requests.clear()
    context = browser.new_context()
    context.new_page().goto(f"{site.url}rules")
    for _ in range(40):
        if ("GET", "/logout") in site.requests:
            break
        context.pages[0].wait_for_timeout(50)
    context.close()
    assert ("GET", "/logout") in site.requests


def test_a_missing_function_is_not_reported_as_a_defect_of_the_website(visit, site) -> None:
    tab, guard = visit("/needs-worker")
    errors = [event for event in guard.events if event.kind == "page_error"]
    assert len(errors) == 1 and errors[0].policy_related and guard.explains(errors[0].message)
    assert not guard.explains("ReferenceError: Cart is not defined") and not guard.explains("SharedWorker started")
    tab, guard = visit("/careful")
    assert tab.title() == "alone" and guard.events == []


def test_a_browser_that_does_not_start_does_not_stop_the_next_step(monkeypatch, tmp_path) -> None:
    """An instance of Playwright that stays open lets every later step of the run fail with a misleading error."""
    def refuse(*_):
        raise RuntimeError("no such browser")

    monkeypatch.setattr(functional_executor, "start_browser", refuse)
    search = TestCase(id="FUNC-1", title="Search", category="search", actions=[FunctionalAction(action="navigate", selector="http://127.0.0.1:9/")])

    def steps() -> str:
        FunctionalExecutor(RunRequest(url="http://127.0.0.1:9/"), tmp_path).execute_suite([search])
        with sync_playwright() as playwright:
            return playwright.chromium.name

    with ThreadPoolExecutor(1) as thread:
        assert thread.submit(steps).result(60) == "chromium"
    assert search.status == "error" and "no such browser" in search.failure_reason


@pytest.mark.parametrize("mode", ["exploratory", "autonomous"])
def test_no_website_is_opened_if_the_guard_cannot_be_installed(monkeypatch, tmp_path, mode: str) -> None:
    """An error at this point must not leave a browser that may go anywhere."""
    visitors = []

    def start(request, _state):
        visitors.append(request.headers.get("user-agent", ""))
        return page("Start", "<h1>Start</h1>")

    def refuse(*_, **__):
        raise RuntimeError("requests cannot be intercepted")

    monkeypatch.setattr(BrowserContext, "route", refuse)
    with RunningSite(Site("start", start, Manifest("one page"))) as website, ThreadPoolExecutor(1) as thread:
        request = RunRequest(url=website.url, workflow_mode=mode, max_pages=2, db_url=f"sqlite:///{(tmp_path / 'runs.sqlite').as_posix()}")
        result = thread.submit(run, request, str(tmp_path)).result(120)
    assert not [visitor for visitor in visitors if "Chrome" in visitor]
    assert result.status != "completed" and "requests cannot be intercepted" in str(result.to_dict())
