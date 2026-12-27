"""Requests that HINSHO sends itself reach permitted addresses only, whatever a redirect or a name service says."""
from __future__ import annotations

import re
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import MagicMock
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest
from controlled_sites import Response, as_json, redirect
from local_internet import INTERNAL, METADATA, PARTNER, PUBLIC, THIS_COMPUTER, LocalInternet
from stored_runs import result

from qa_agent.browsering.functional_executor import FunctionalExecutor
from qa_agent.core.models import FunctionalAction, PageSnapshot, RunRequest, TestCase
from qa_agent.exports import integrations
from qa_agent.logic.guarded_http import MAX_BYTES, RefusedAddress, guarded_urlopen
from qa_agent.logic.safety import validate_network_target_safety
from qa_agent.orchestration.agent import _send_notifications
from qa_agent.testing.audits import check_csrf_protection, check_rate_limiting
from qa_agent.testing.authorization import _api_request
from qa_agent.testing.load import _start_page

SECRETS = {"Authorization": "Bearer TOKEN", "X-QA-Token": "TOKEN", "Cookie": "session=TOKEN"}
THIS_COMPUTER_FORMS = [
    "127.0.0.1", "127.1", "127.0.0.53", "0x7f000001", "2130706433", "0177.0.0.1", "[::1]", "[::ffff:127.0.0.1]", "[::ffff:7f00:1]",
    "localhost", "LOCALHOST", "localhost.", "app.localhost", "development.example",
]


@pytest.fixture
def internet(monkeypatch):
    with LocalInternet(monkeypatch) as internet:
        internet.names["development.example"] = internet.names["app.localhost"] = [[THIS_COMPUTER]]
        internet.names["internal.example"] = [[INTERNAL]]
        internet.names["both.example"] = [[PUBLIC, INTERNAL]]
        yield internet


@pytest.mark.parametrize("address", [
    # other kinds of addresses
    "", "/relative", "http://", "file:///etc/hosts", "FILE:///C:/Windows/win.ini", "ftp://files.example/x", "gopher://files.example/x", "data:application/json,{}", "javascript:alert(1)",
    # services of cloud providers, in every spelling a system understands
    "http://169.254.169.254/latest/meta-data/", "http://metadata.google.internal/", "http://100.100.100.200/", "http://169.254.10.10/", "http://2852039166/", "http://0xa9fea9fe/",
    "http://0251.0376.0251.0376/", "http://169.254.43518/", "http://[::ffff:169.254.169.254]/", "http://[::ffff:a9fe:a9fe]/", "http://[fd00:ec2::254]/", "https://169.254.169.254./",
    # private and otherwise internal networks
    "http://10.0.0.5/", "http://172.16.0.1/", "http://192.168.1.1/", "http://100.64.0.1/", "http://0.0.0.0/", "http://224.0.0.1/", "http://255.255.255.255/", "http://167772165/",
    "http://[::]/", "http://[fc00::1]/", "http://[fe80::1]/", "http://[fec0::1]/", "http://[::ffff:10.0.0.5]/", "http://[::ffff:a00:5]/",
    # IPv6 addresses that lead to an internal IPv4 address: 6to4, Teredo, NAT64
    "http://[2002:a00:5::1]/", "http://[2001:0:4136:e378:8000:63bf:f5ff:fffa]/", "http://[64:ff9b::a00:5]/", "http://[64:ff9b::a9fe:a9fe]/",
    # names that lead there, also as one address of several, and the host of a container
    "http://internal.example/", "http://both.example/", "http://host.docker.internal/", "http://gateway.docker.internal:8080/",
    # a host that programs read differently, and an address with a password
    "http://shop.example\\@10.0.0.5/", "http://10.0.0.5\\@shop.example/", "http://shop.example%2f@10.0.0.5/", "http://user:secret@shop.example/", "http://shop.example:99999/",
])
def test_a_prohibited_address_is_refused_before_anything_is_connected(internet, address: str) -> None:
    internet.serve(PUBLIC, "shop.example")
    with pytest.raises(RefusedAddress) as refused:
        guarded_urlopen(address)
    assert internet.connections == []
    assert "secret" not in str(refused.value)


@pytest.mark.parametrize("address", ["http://shop.example/a?b=c", "https://shop.example/a?b=c", "http://93.184.216.34/a?b=c", "http://SHOP.example.:8080/a?b=c", "http://[::ffff:93.184.216.34]/a?b=c"])
def test_public_addresses_are_permitted(address: str, monkeypatch) -> None:
    with LocalInternet(monkeypatch) as internet:
        received = internet.serve(PUBLIC, "shop.example", routes={"/a": as_json({"ok": True})})
        assert validate_network_target_safety(address) == (True, "Valid target URL")
        if address.startswith("https:"):
            return  # the test servers have no certificate
        with guarded_urlopen(address) as response:
            assert (response.status, response.read()) == (200, b'{"ok": true}')
        assert [(r.method, r.path, r.query) for r in received] == [("GET", "/a", {"b": "c"})]


@pytest.mark.parametrize("host", THIS_COMPUTER_FORMS)
def test_only_a_test_of_a_local_website_reaches_this_computer(internet, host: str) -> None:
    for address in (THIS_COMPUTER, "127.0.0.53", "::1"):
        internet.serve(address, routes={"*": Response("local service")})
    with pytest.raises(RefusedAddress):
        guarded_urlopen(f"http://{host}/", allow_loopback=False)
    assert internet.connections == []
    assert guarded_urlopen(f"http://{host}/").read() == b"local service"  # the tester chose the address


@pytest.mark.parametrize("hops", [1, 3])
@pytest.mark.parametrize("location", [
    "http://169.254.169.254/latest/meta-data/", "//169.254.169.254/x", "/\\169.254.169.254/x", "\\\\169.254.169.254\\x", "///169.254.169.254/x", "http:///169.254.169.254/x", "http:/\\169.254.169.254/x",
    "http:\t//169.254.169.254/x", " http://0xa9fea9fe/x", "http://10.0.0.5/admin", "http://internal.example/", "http://[::ffff:10.0.0.5]/", "http://127.0.0.1/", "http://localhost:6379/", "http://[::1]/",
    "http://development.example/", "file:///etc/hosts", "ftp://files.example/", "http://user:secret@shop.example/",
])
def test_every_redirect_is_judged_like_a_first_address(internet, location: str, hops: int) -> None:
    steps = {f"/{n}": redirect(f"/{n + 1}") for n in range(1, hops)} | {f"/{hops}": Response(status=302, headers={"Location": location})}
    internet.serve(PUBLIC, "shop.example", routes=steps)
    prohibited = [internet.serve(address, routes={"*": Response("internal")}) for address in (METADATA, INTERNAL, THIS_COMPUTER, "::1")]
    with pytest.raises(RefusedAddress) as refused:
        guarded_urlopen("http://shop.example/1")
    assert not any(prohibited)
    assert set(internet.connections) == {PUBLIC}
    assert "secret" not in str(refused.value)


def test_a_local_website_may_redirect_to_another_local_service(internet) -> None:
    internet.serve(THIS_COMPUTER, routes={"/old": redirect("http://localhost:8080/new"), "/new": Response("moved")})
    assert guarded_urlopen("http://127.0.0.1/old").read() == b"moved"


@pytest.mark.parametrize("answers_before", [1, 2, 3, 4])
@pytest.mark.parametrize("internal", [THIS_COMPUTER, METADATA, INTERNAL])
def test_a_name_that_changes_its_address_leads_nowhere(internet, internal: str, answers_before: int) -> None:
    public, prohibited = internet.serve(PUBLIC, routes={"*": Response("public")}), internet.serve(internal, routes={"*": Response("internal")})
    internet.names["rebind.example"] = [[PUBLIC]] * answers_before + [[internal]]
    try:
        assert guarded_urlopen("http://rebind.example/").read() == b"public"
    except RefusedAddress:
        assert public == []
    assert prohibited == [] and internal not in internet.connections


def test_credentials_stay_with_the_origin_they_were_meant_for(internet) -> None:
    shop = internet.serve(PUBLIC, "shop.example", routes={"/here": redirect("/there"), "/there": Response("ok"), "/away": redirect("http://partner.example/x"), "/port": redirect("http://shop.example:81/there")})
    partner = internet.serve(PARTNER, "partner.example", routes={"/x": Response("ok")})
    for path in ("here", "away", "port"):
        guarded_urlopen(Request(f"http://shop.example/{path}", headers={**SECRETS, "Accept": "application/json"}))
    sent = {(r.path, r.headers["host"]): "TOKEN" in str(r.headers) for r in shop + partner}
    assert sent == {("/here", "shop.example"): True, ("/there", "shop.example"): True, ("/away", "shop.example"): True, ("/port", "shop.example"): True, ("/x", "partner.example"): False, ("/there", "shop.example:81"): False}
    assert partner[0].headers["accept"] == "application/json"


@pytest.mark.parametrize(("method", "status", "followed"), [("POST", 302, "GET"), ("POST", 303, "GET"), ("POST", 307, ""), ("POST", 308, ""), ("PUT", 302, ""), ("DELETE", 303, ""), ("PATCH", 301, "")])
def test_an_action_is_never_repeated_by_a_redirect(internet, method: str, status: int, followed: str) -> None:
    received = internet.serve(PUBLIC, "shop.example", routes={"/save": Response(status=status, headers={"Location": "/done"}), "/done": Response("done")})
    try:
        guarded_urlopen(Request("http://shop.example/save", data=b'{"password": "x"}', headers={"Content-Type": "application/json"}, method=method))
    except HTTPError as answer:
        assert (answer.code, followed) == (status, "")
    assert [(r.method, r.path, bool(r.raw)) for r in received] == [(method, "/save", True)] + ([(followed, "/done", False)] if followed else [])


def test_a_redirect_to_another_origin_can_be_left_alone(internet) -> None:
    internet.serve(PUBLIC, "shop.example", routes={"/here": redirect("/there"), "/there": Response("ok"), "/away": redirect("http://partner.example/x")})
    partner = internet.serve(PARTNER, "partner.example")
    assert guarded_urlopen("http://shop.example/here", same_origin_only=True).read() == b"ok"
    with pytest.raises(HTTPError) as answer:
        guarded_urlopen("http://shop.example/away", same_origin_only=True)
    assert answer.value.code == 302 and partner == []


def test_answers_are_limited(internet) -> None:
    received = internet.serve(PUBLIC, "shop.example", routes={"/large": Response("x" * (MAX_BYTES + 1)), "/loop": redirect("/loop"), "/error": Response("why", 503)})
    with pytest.raises(URLError, match="larger than"):
        guarded_urlopen("http://shop.example/large")
    with pytest.raises(URLError, match="redirects"):
        guarded_urlopen("http://shop.example/loop")
    assert len(received) == 12
    with pytest.raises(HTTPError) as error:
        guarded_urlopen("http://shop.example/error")
    assert (error.value.code, error.value.read()) == (503, b"why")


def test_a_server_that_only_drips_cannot_hold_up_a_run() -> None:
    class Drip(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            for _ in range(100):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.1)

        def log_message(self, *args) -> None:
            pass

    class Server(HTTPServer):
        def handle_error(self, *args) -> None:
            pass

    server = Server(("127.0.0.1", 0), Drip)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    started = time.monotonic()
    with pytest.raises(URLError, match="longer than 1 seconds"):
        guarded_urlopen(f"http://127.0.0.1:{server.server_port}/", timeout=1)
    assert time.monotonic() - started < 3
    server.shutdown()
    server.server_close()


# ----------------------------------------------------------------------
# The parts of HINSHO that use it
# ----------------------------------------------------------------------

def test_messages_about_a_run_reach_permitted_addresses_only(internet, caplog) -> None:
    chat = internet.serve(PUBLIC, "chat.example", routes={
        "/hooks/SECRET": Response("ok"), "/moved": redirect("http://10.0.0.5/x"), "/repeat": Response(status=307, headers={"Location": "http://partner.example/x"}),
    })
    partner, internal = internet.serve(PARTNER, "partner.example"), internet.serve(INTERNAL, routes={"*": Response("internal")})
    webhooks = ["http://chat.example/hooks/SECRET", "http://chat.example/moved", "http://chat.example/repeat", "http://10.0.0.5/SECRET", "http://internal.example/SECRET", "file:///SECRET"]
    _send_notifications(result("run_1", "http://shop.example", ""), RunRequest(url="http://shop.example/", notification_webhooks=webhooks))
    assert [(r.method, r.path) for r in chat] == [("POST", "/hooks/SECRET"), ("POST", "/moved"), ("POST", "/repeat")]
    assert partner == [] == internal
    assert caplog.text.count("was not delivered") == 5 and "SECRET" not in caplog.text
    for address in webhooks[1:]:
        with pytest.raises(URLError):
            integrations._post_json(address, {})
    assert partner == [] == internal


def test_a_load_test_starts_at_the_website_itself(internet) -> None:
    """The load tools follow no redirect, so the start page is looked up once and never leads to somebody else."""
    internet.serve(PUBLIC, "shop.example", routes={"/": redirect("/start"), "/start": Response("Start"), "/away": redirect("http://partner.example/sign-in"), "/internal": redirect("http://10.0.0.5/")})
    partner, internal = internet.serve(PARTNER, "partner.example"), internet.serve(INTERNAL)
    starts = [_start_page(RunRequest(url=f"http://shop.example/{path}")) for path in ("", "away", "internal")]
    assert starts == ["http://shop.example/start", "http://shop.example/away", "http://shop.example/internal"]
    assert partner == [] == internal


def test_checks_of_roles_and_answers_take_no_credentials_to_another_server(internet, tmp_path) -> None:
    shop = internet.serve(PUBLIC, "shop.example", routes={"/api/admin": redirect("http://partner.example/x"), "/api/internal": redirect("http://10.0.0.5/x"), "/api/items": as_json([])})
    partner, internal = internet.serve(PARTNER, "partner.example"), internet.serve(INTERNAL, routes={"*": as_json({"role": "admin"})})
    assert [(_api_request(f"http://shop.example/api/{path}", "GET", SECRETS) or {}).get("status") for path in ("admin", "internal", "items")] == [302, 302, 200]
    executor = FunctionalExecutor(RunRequest(url="http://shop.example/"), tmp_path)
    for path, passed in (("/api/items", True), ("/api/admin", False), ("/api/internal", False)):
        answer = executor._execute_action(MagicMock(), FunctionalAction("assert_response", selector=path, expected_status=200), TestCase(id="T1", title="API", category="api"))
        assert answer.passed is passed
    assert partner == [] == internal and len(shop) == 6


def test_active_probes_stay_on_the_website(internet) -> None:
    shop = internet.serve(PUBLIC, "shop.example", routes={"/settings": redirect("http://partner.example/x"), "/": redirect("http://10.0.0.5/")})
    partner, internal = internet.serve(PARTNER, "partner.example"), internet.serve(INTERNAL)
    actions = ["/settings", "http://partner.example/x", "/\\partner.example/x", "/account/delete", "/checkout", "/private/save"]
    pages = [PageSnapshot(f"http://shop.example/{n}", "Form", 200, forms_detail=[{"method": "post", "action": action, "input_count": 1, "has_csrf_token": True}]) for n, action in enumerate(actions)]
    request = RunRequest(url="http://shop.example/", security_authorized=True, allow_active_security_probes=True, excluded_paths=["/private"])
    check_csrf_protection(request, pages)
    assert [(r.method, r.path) for r in shop] == [("POST", "/settings")]
    check_rate_limiting(request, pages)
    assert partner == [] == internal


def test_nothing_else_opens_connections_itself() -> None:
    """Every other module has to use guarded_urlopen. The address of the AI provider is set by the operator alone."""
    package = Path(__file__).resolve().parents[1] / "qa_agent"
    direct = re.compile(r"urllib\.request import [^\n#]*\burlopen\b|request\.urlopen|\bhttp\.client\b|create_connection|build_opener|^\s*(?:import|from) (?:requests|httpx|aiohttp|urllib3)\b", re.MULTILINE)
    assert {path.relative_to(package).as_posix() for path in package.rglob("*.py") if direct.search(path.read_text(encoding="utf-8"))} == {"logic/guarded_http.py", "logic/reasoning.py"}
