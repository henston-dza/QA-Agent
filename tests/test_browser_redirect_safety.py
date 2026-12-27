"""A browser session stays with the tested website, whatever its server answers.

Browsers follow redirects on their own and read some addresses differently from Python. Both modes share one guard,
so everything here is checked for the autonomous and for the exploratory sessions.
"""
from __future__ import annotations

import socket
from collections import Counter
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest
from controlled_sites import PNG, Manifest, Request, Response, RunningSite, Site, page, redirect
from playwright.sync_api import Error, sync_playwright

from qa_agent.browsering.sessions import BrowserSessions, open_guarded
from qa_agent.core.models import RunRequest
from qa_agent.logic.network_guard import WorkflowNetworkInterceptor
from qa_agent.logic.safety import resolve_url

METADATA = "http://169.254.169.254/latest/meta-data/"


@pytest.fixture(scope="module")
def outside():
    def handler(req: Request, state: dict[str, Any]) -> Response:
        if req.path.endswith(".css"):
            return Response("h1{color:rgb(1, 2, 3)}", content_type="text/css")
        return Response(PNG, content_type="image/png") if req.path.endswith(".png") else page("Outside", "<h1>Outside</h1>")

    with RunningSite(Site("outside", handler, Manifest("another origin"))) as site:
        yield site


@pytest.fixture(scope="module")
def inside(outside):
    foreign = urlsplit(outside.url).netloc

    def handler(req: Request, state: dict[str, Any]) -> Response:
        times = state.setdefault("times", Counter())
        times[req.path] += 1
        state.setdefault("bodies", []).append((req.method, req.path, req.raw))
        own = req.headers["host"]
        answers = {
            # addresses that urljoin takes for a path on this website
            "/plain": f"//{foreign}/x", "/backslash": f"/\\{foreign}/x", "/two-backslashes": f"\\\\{foreign}\\x", "/three-slashes": f"///{foreign}/x", "/scheme": f"http:///{foreign}/x",
            "/user-name": f"http://{foreign}\\@{own}/x", "/metadata": METADATA, "/second-step": "/plain",
            # what must keep working
            "/moved": "/moved-again", "/moved-again": "/here?a=1&b=<x>", "/picture.png": "/own.png",
            # the first request of the guard gets a harmless page, the browser a redirect
            "/changing": "/changes", "/changing-metadata": "/changes-metadata",
        }
        if req.path in answers:
            return redirect(answers[req.path])
        if req.path == "/changes":
            return page("Harmless", "<h1>Harmless</h1>") if times[req.path] % 2 else redirect(f"{outside.url}secret")
        if req.path == "/changes-metadata":
            return page("Harmless", "<h1>Harmless</h1>") if times[req.path] % 2 else redirect(METADATA)
        if req.path in ("/drops-once", "/drops-twice") and times[req.path] < (2 if req.path == "/drops-once" else 3):
            raise ConnectionAbortedError
        if req.path == "/drops-twice":
            return redirect(f"{outside.url}secret")
        if req.path == "/save":
            return redirect("/here")
        if req.path == "/own.png":
            return Response(PNG, content_type="image/png")
        if req.path == "/links":
            return page("Links", '<h1>Links</h1><a id="changing" target="_blank" href="/changing">A</a><a id="moved" target="_blank" href="/moved">B</a>')
        if req.path == "/form":
            return page("Form", '<h1>Form</h1><form method="post" action="/save"><input name="password" value="secret"><button>Save</button></form>')
        if req.path == "/look":
            return page("Look", f'<h1>Look</h1><img id="own" src="/own.png"><img id="moved" src="/picture.png"><img id="foreign" src="{outside.url}logo.png"><link rel="stylesheet" href="{outside.url}style.css">')
        if req.path == "/leaks":
            return page("Leaks", f"""<h1>Leaks</h1><iframe src="{outside.url}frame"></iframe><object data="{outside.url}object"></object><embed src="{outside.url}embed">
              <link rel="prefetch" href="{outside.url}prefetch"><link rel="preload" as="fetch" href="{outside.url}preload"><link rel="manifest" href="{outside.url}manifest"><svg><use href="{outside.url}use.svg#a"></use></svg>
              <video><track default src="{outside.url}track"></video><a id="ping" href="#x" ping="{outside.url}ping">Ping</a><iframe name="target"></iframe><form id="f" target="target" action="{outside.url}form"></form>""",
              script=f"""new EventSource('{outside.url}events'); fetch('{outside.url}fetch', {{mode: 'no-cors'}}).catch(() => 0); navigator.sendBeacon('{outside.url}beacon', 'x'); document.getElementById('f').submit();
              try {{ new WebSocket('{outside.url.replace("http", "ws")}socket') }} catch (e) {{}} const x = new XMLHttpRequest(); x.open('GET', '{outside.url}xhr'); x.send();""")
        return page("Here", "<h1>Here</h1>")

    with RunningSite(Site("inside", handler, Manifest("redirects everywhere"))) as site:
        yield site


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture(params=["autonomous", "exploratory"])
def session(request, browser, inside, outside):
    inside.requests.clear()
    outside.requests.clear()
    inside.state.clear()
    opened = BrowserSessions(inside.url, allow_mutations=True, browser=browser).main if request.param == "autonomous" else open_guarded(browser, RunRequest(url=inside.url))
    yield opened
    opened.page.context.close()


def count(site: RunningSite, method: str, path: str) -> int:
    return site.requests.count((method, path))


# ----------------------------------------------------------------------
# What must not happen
# ----------------------------------------------------------------------

@pytest.mark.parametrize("path", ["plain", "backslash", "two-backslashes", "three-slashes", "scheme", "user-name", "second-step", "metadata", "drops-twice", "changing", "changing-metadata"])
def test_no_redirect_leaves_the_website(session, inside, outside, path: str) -> None:
    with pytest.raises(Error):
        session.page.goto(inside.url + path, timeout=8000)
    assert outside.requests == []
    assert session.guard.blocked_requests and all(b["prevented"] for b in session.guard.blocked_requests)


def test_a_new_window_is_guarded_as_well(session, inside, outside) -> None:
    session.page.goto(inside.url + "links")
    session.page.click("#changing")
    session.page.wait_for_timeout(700)
    assert outside.requests == [] and session.guard.blocked_requests


def test_nothing_on_a_page_reaches_another_server(session, inside, outside) -> None:
    session.page.goto(inside.url + "leaks")
    session.page.click("#ping")
    session.page.wait_for_timeout(700)
    assert outside.requests == []
    assert {"WEBSOCKET", "GET"} <= {b["method"] for b in session.guard.blocked_requests}


def test_a_form_is_sent_once_and_its_data_are_not_repeated(session, inside) -> None:
    session.page.goto(inside.url + "form")
    session.page.click("button")
    session.page.wait_for_url("**/here")
    assert [sent for sent in inside.state["bodies"] if "secret" in sent[2]] == [("POST", "/save", "password=secret")]
    assert {method for method, path in inside.requests if path == "/here"} == {"GET"}


def test_a_request_that_failed_is_not_sent_a_second_time(session, inside) -> None:
    session.page.goto(inside.url)
    outcome = session.page.evaluate("() => fetch('/drops-once', {method: 'POST', body: 'x'}).then(r => r.status, () => 'failed')")
    assert outcome == "failed" and count(inside, "POST", "/drops-once") == 1


def test_a_server_that_turns_out_to_be_internal_is_not_shown() -> None:
    """A name was permitted, but the connection ended at another address, which is only known afterwards."""
    def answered_by(address: Any) -> SimpleNamespace:
        return SimpleNamespace(server_addr=lambda: address)

    guard = WorkflowNetworkInterceptor("http://93.184.216.34/")
    for internal in ("127.0.0.1", "::1", "10.0.0.5", "169.254.169.254", "::ffff:10.0.0.5"):
        assert guard._wrong_server("http://93.184.216.34/", answered_by({"ipAddress": internal, "port": 80}))
    for unremarkable in ({"ipAddress": "93.184.216.35", "port": 443}, None, {}):
        assert not guard._wrong_server("http://93.184.216.34/", answered_by(unremarkable))
    assert not WorkflowNetworkInterceptor("http://localhost/")._wrong_server("http://localhost/", answered_by({"ipAddress": "127.0.0.1", "port": 80}))


def test_a_name_that_changes_its_address_is_not_given_to_the_browser(browser, inside, monkeypatch) -> None:
    """HINSHO is told a public address, while the browser would be led to a server on this computer."""
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: real("93.184.216.34" if host == "rebind.example" else host, *a, **k))
    address = inside.url.replace("127.0.0.1", "rebind.example")
    inside.requests.clear()
    misled = browser.browser_type.launch(args=["--host-resolver-rules=MAP rebind.example 127.0.0.1"])
    try:
        misled.new_page().goto(address)
        assert inside.requests  # without the guard the browser gets there
        inside.requests.clear()
        with pytest.raises(Error):
            BrowserSessions(address, browser=misled).main.page.goto(address, timeout=8000)
    finally:
        misled.close()
    assert inside.requests == []


# ----------------------------------------------------------------------
# What must keep working
# ----------------------------------------------------------------------

@pytest.mark.parametrize(("path", "arrives"), [("moved", "/here?a=1&b=%3Cx%3E"), ("drops-once", "/drops-once"), ("here#part", "/here#part")])
def test_ordinary_pages_are_shown(session, inside, path: str, arrives: str) -> None:
    session.page.goto(inside.url + path, timeout=8000)
    assert session.page.url == inside.url.rstrip("/") + arrives and session.page.inner_text("h1") == "Here"
    assert session.guard.blocked_requests == []


def test_an_ordinary_new_window_ends_at_its_address(session, inside) -> None:
    session.page.goto(inside.url + "links")
    with session.page.context.expect_page() as opened:
        session.page.click("#moved")
    opened.value.wait_for_url("**/here?**")
    assert opened.value.inner_text("h1") == "Here" and session.guard.blocked_requests == []


def test_pictures_and_styles_of_other_servers_are_shown(session, inside) -> None:
    session.page.goto(inside.url + "look", wait_until="load")
    sizes = session.page.evaluate("() => ['own', 'moved', 'foreign'].map(id => document.getElementById(id).naturalWidth)")
    assert sizes == [1, 1, 1]
    assert session.page.evaluate("getComputedStyle(document.querySelector('h1')).color") == "rgb(1, 2, 3)"


REFERENCES = [
    "x", "/x", "./x", "../x", "?q=1", "#part", "", "//other.example/x", "/\\other.example/x", "\\\\other.example\\x", "\\/other.example/x", "///other.example/x", "////other.example/x", "http:///other.example/x",
    "http:/other.example/x", "http:other.example/x", "https:other.example/x", "https:/other.example", "HTTP://OTHER.example/x", "http:\\\\other.example/x", "http://other.example\\@site.example/x", "/x\\y?a=\\b#\\c",
    "\t//other.example/x", "/\t/other.example/x", "ht\ntp://other.example/x", " http://other.example/x ", "http://other.example:80/x", "//user@other.example/x", "/x//y", "http://", "//", "http://[broken", "/%2fother.example/x",
]


@pytest.mark.parametrize("base", ["http://site.example/folder/page", "https://site.example:8443/"])
def test_links_are_read_like_in_the_browser(browser, base: str) -> None:
    """The guard judges the server that the browser would ask."""
    tab = browser.new_page()
    hosts = tab.evaluate("([refs, base]) => refs.map(r => { try { return new URL(r, base).host } catch (e) { return null } })", [REFERENCES, base])
    tab.close()

    def host(url: str) -> str | None:
        try:
            parts = urlsplit(url)
            name, port = parts.netloc.split("\\")[0].rpartition("@")[2].lower(), {"http": ":80", "https": ":443"}.get(parts.scheme, "")
        except ValueError:
            return None
        return name.removesuffix(port) or None

    assert {r: host(resolve_url(base, r)) for r in REFERENCES} == dict(zip(REFERENCES, hosts))
