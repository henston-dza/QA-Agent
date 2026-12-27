"""An API description may name any server. HINSHO judges each one first and trusts only those the tester entered."""
from __future__ import annotations

import json
from typing import Any

import pytest
from controlled_sites import Response, as_json, redirect, run_site
from local_internet import INTERNAL, METADATA, PARTNER, PUBLIC, THIS_COMPUTER, LocalInternet

from qa_agent.core.models import Credentials, Finding, PageSnapshot, RoleAccount, RunRequest
from qa_agent.core.target_url import TargetUrlConfigurationError
from qa_agent.logic.safety import SafetyError, validate_scope
from qa_agent.testing.api import api_smoke_test

HEADERS = {"Authorization": "Bearer TOKEN", "X-QA-Token": "TOKEN"}
INTERNAL_ADDRESSES = [
    "http://169.254.169.254/x", "http://2852039166/x", "http://[::ffff:169.254.169.254]/x", "http://metadata.google.internal/x", "http://10.0.0.5:8080/x", "http://internal.example/x", "http://[::ffff:10.0.0.5]/x",
]
PROHIBITED = [  # in what a website or a description says during the test of a public website
    *INTERNAL_ADDRESSES, "http://127.0.0.1:6379/x", "http://localhost/x", "http://[::1]/x", "http://development.example/x", "//10.0.0.5/x", "/\\10.0.0.5/x", "http:///10.0.0.5/x",
]
OPERATIONS = {"/items": {"get": {}, "post": {}, "delete": {}, "put": {}}}


@pytest.fixture
def internet(monkeypatch):
    with LocalInternet(monkeypatch) as internet:
        internet.names |= {"internal.example": [[INTERNAL]], "metadata.google.internal": [[METADATA]], "development.example": [[THIS_COMPUTER]]}
        internet.internal = [internet.serve(address, routes={"*": as_json({"paths": {"/from-an-internal-server": {"get": {}}}})}) for address in (METADATA, INTERNAL, THIS_COMPUTER, "::1")]
        yield internet


def description(server: str | None = None, paths: Any = None) -> Response:
    return as_json({"openapi": "3.0.0", **({"servers": [{"url": server}]} if server is not None else {}), "paths": OPERATIONS if paths is None else paths})


def run(address: str = "http://shop.example/openapi.json", pages: list[PageSnapshot] | None = None, **settings: Any) -> dict[str, Finding]:
    settings = {"environment": "production", "allow_production": True, "api_headers": HEADERS, "allow_api_mutations": True, **settings}
    return {f.id: f for f in api_smoke_test(RunRequest(url="http://shop.example/", api_documentation_url=address, **settings), pages or [])}


def calls(received: list) -> set[tuple[str, str]]:
    return {(r.method, r.path) for r in received}


# ----------------------------------------------------------------------
# Where the description is read from
# ----------------------------------------------------------------------

@pytest.mark.parametrize("address", [*INTERNAL_ADDRESSES, "ftp://files.example/openapi.json", "FILE"])
def test_the_description_is_read_from_permitted_addresses_only(internet, tmp_path, address: str) -> None:
    shop = internet.serve(PUBLIC, "shop.example")
    if address == "FILE":
        (tmp_path / "openapi.json").write_text(json.dumps({"paths": {"/from-a-file": {"get": {}}}}))
        address = (tmp_path / "openapi.json").as_uri()
    findings = run(address)
    assert not any(internet.internal) and shop == []
    assert findings["API-DOC-INFO"].is_bug is False


@pytest.mark.parametrize("hops", [1, 2])
@pytest.mark.parametrize("location", [*PROHIBITED, "file:///etc/hosts"])
def test_the_description_is_not_followed_into_a_prohibited_network(internet, location: str, hops: int) -> None:
    routes = {"/openapi.json": redirect("/moved" if hops == 2 else location), "/moved": redirect(location)}
    shop = internet.serve(PUBLIC, "shop.example", routes=routes)
    findings = run()
    assert not any(internet.internal)
    assert len(shop) == hops and findings["API-DOC-INFO"].is_bug is False


def test_the_description_may_move_to_another_public_address(internet) -> None:
    shop = internet.serve(PUBLIC, "shop.example", routes={"/openapi.json": redirect("http://partner.example/openapi.json"), "/items": as_json([])})
    partner = internet.serve(PARTNER, "partner.example", routes={"/openapi.json": description("http://shop.example")})
    assert "API-DOC-INFO" not in run(allow_api_mutations=False)
    assert calls(partner) == {("GET", "/openapi.json")} and ("GET", "/items") in calls(shop)
    assert "TOKEN" not in str(partner[0].headers)


# ----------------------------------------------------------------------
# Which server is tested
# ----------------------------------------------------------------------

@pytest.mark.parametrize("server", [*PROHIBITED, "file:///etc", "ftp://files.example", "http://", "//", "http://[10.0.0.5", "http://shop.example:port/"])
def test_a_server_from_the_description_is_judged_before_it_is_used(internet, server: str) -> None:
    shop = internet.serve(PUBLIC, "shop.example", routes={"/openapi.json": description(server)})
    findings = run()
    assert not any(internet.internal)
    assert calls(shop) == {("GET", "/openapi.json")}
    assert findings["API-SERVER-INFO"].is_bug is False


@pytest.mark.parametrize("answers_before", [1, 2, 3, 4])
def test_a_server_whose_name_changes_its_address_is_not_reached(internet, answers_before: int) -> None:
    internet.serve(PUBLIC, "shop.example", routes={"/openapi.json": description("http://rebind.example")})
    internet.names["rebind.example"] = [[PARTNER]] * answers_before + [[THIS_COMPUTER]]
    internet.serve(PARTNER, routes={"*": as_json([])})
    run()
    assert not any(internet.internal)


def test_credentials_and_changes_stay_with_the_servers_the_tester_entered(internet) -> None:
    internet.serve(PUBLIC, "shop.example", routes={"/openapi.json": description("http://partner.example:80/v1")})
    partner = internet.serve(PARTNER, "partner.example", routes={"/v1/items": as_json([])})
    accounts = [RoleAccount(role, Credentials(), api_headers={"Authorization": f"Bearer {role}-TOKEN"}) for role in ("admin", "guest")]
    findings = run(security_authorized=True, role_accounts=accounts)
    assert calls(partner) == {("GET", "/v1/items")}
    assert "TOKEN" not in str([r.headers for r in partner])
    assert "partner.example" in findings["API-SERVER-INFO"].actual


@pytest.mark.parametrize("may_change", [True, False])
def test_the_api_the_tester_entered_is_tested_with_headers_and_permission(internet, may_change: bool) -> None:
    internet.serve(PUBLIC, "shop.example", routes={"/openapi.json": description("http://partner.example/elsewhere", {
        **OPERATIONS, "/orders": {"post": {}}, "/users/{id}": {"get": {}}, "/invoices": {"get": {}, "post": {"operationId": "payInvoice"}}, "/passwords": {"put": {"summary": "Change the password"}},
    })})
    api = internet.serve(PARTNER, "api.example", routes={"*": as_json([])})
    findings = run(api_base_url="http://api.example/v1", allow_api_mutations=may_change)
    changes = {("POST", "/v1/items"), ("PUT", "/v1/items")} if may_change else set()
    assert calls(api) == {("GET", "/v1/items"), ("GET", "/v1/invoices")} | changes
    assert all(r.headers["authorization"] == "Bearer TOKEN" == r.headers["x-qa-token"].replace("TOKEN", "Bearer TOKEN") for r in api)
    assert ("API-WRITE-INFO" in findings) is may_change
    if may_change:
        assert all(left_out in findings["API-WRITE-INFO"].actual for left_out in ("DELETE /items", "POST /invoices", "PUT /passwords"))


@pytest.mark.parametrize("server", ["/v1", "v1", "./v1/", "http://shop.example/v1", "http://shop.example:80/v1/", "//shop.example/v1?x=1#y"])
def test_every_way_to_write_the_own_server_is_understood(internet, server: str) -> None:
    shop = internet.serve(PUBLIC, "shop.example", routes={"/openapi.json": description(server), "/v1/items": as_json([])})
    findings = run(allow_api_mutations=False)
    assert ("GET", "/v1/items") in calls(shop) and "API-SERVER-INFO" not in findings
    assert next(r for r in shop if r.path == "/v1/items").headers["authorization"] == "Bearer TOKEN"


@pytest.mark.parametrize("path", ["//10.0.0.5/x", "//partner.example/x", "/\\10.0.0.5/x", "http://10.0.0.5/x", "@10.0.0.5/x", ":80@10.0.0.5/x", ".partner.example/x"])
def test_a_path_cannot_name_another_server(internet, path: str) -> None:
    internet.serve(PUBLIC, "shop.example", routes={"/openapi.json": description(paths={path: {"get": {}}})})
    partner = internet.serve(PARTNER, "partner.example", "shop.example.partner.example")
    run()
    assert not any(internet.internal) and partner == []


# ----------------------------------------------------------------------
# What the operations answer
# ----------------------------------------------------------------------

@pytest.mark.parametrize("location", PROHIBITED)
def test_an_operation_is_not_followed_into_a_prohibited_network(internet, location: str) -> None:
    shop = internet.serve(PUBLIC, "shop.example", routes={"/openapi.json": description(paths={"/items": {"get": {}, "post": {}}}), "/items": redirect(location)})
    findings = run(security_authorized=True)
    assert not any(internet.internal) and {("GET", "/items"), ("POST", "/items")} <= calls(shop)
    assert findings["API-REDIRECT-INFO"].is_bug is False


def test_a_redirect_does_not_hand_over_credentials(internet) -> None:
    shop = internet.serve(PUBLIC, "shop.example", routes={"/api/me": redirect("http://partner.example/me"), "/api/old": redirect("/api/new"), "/api/new": as_json([])})
    partner = internet.serve(PARTNER, "partner.example", routes={"*": as_json([])})
    run("", [PageSnapshot("http://shop.example/", "Shop", 200, api_urls=["http://shop.example/api/me", "http://shop.example/api/old"])])
    assert calls(partner) == {("GET", "/me")} and "TOKEN" not in str(partner[0].headers)
    assert next(r for r in shop if r.path == "/api/new").headers["authorization"] == "Bearer TOKEN"


def test_addresses_that_end_a_session_or_are_out_of_bounds_are_not_called(internet) -> None:
    shop = internet.serve(PUBLIC, "shop.example", routes={"*": as_json([]), "/openapi.json": description(paths={p: {"get": {}} for p in ("/items", "/logout", "/users/delete", "/admin/report")})})
    run(excluded_paths=["/admin"])
    assert calls(shop) == {("GET", "/openapi.json"), ("GET", "/items")}


# ----------------------------------------------------------------------
# Local development, malformed descriptions, and what is told about a refusal
# ----------------------------------------------------------------------

def test_a_local_api_is_tested_during_local_development() -> None:
    with run_site("portal") as website, run_site("forms") as api:
        findings = api_smoke_test(RunRequest(url=website.url, api_documentation_url=f"{api.url}openapi.json", api_headers=HEADERS), [])
        assert {f.id for f in findings} == {"API-DOC-INFO"} and ("GET", "/openapi.json") in api.requests  # it was asked, but has no description
        validate_scope(RunRequest(url=website.url, api_documentation_url=f"{api.url}openapi.json", api_base_url=api.url.replace("127.0.0.1", "localhost")))


def test_the_description_of_a_local_website_may_name_another_local_server(internet) -> None:
    internet.internal[2].clear()
    internet.serve("127.0.0.9", routes={"/openapi.json": description("http://127.0.0.1:8080/v1", {"/items": {"get": {}}})})
    api_smoke_test(RunRequest(url="http://127.0.0.9/", api_documentation_url="http://127.0.0.9/openapi.json", api_headers=HEADERS), [])
    assert calls(internet.internal[2]) == {("GET", "/v1/items")}
    assert "TOKEN" not in str(internet.internal[2][0].headers)  # the tester did not enter this server


@pytest.mark.parametrize("content", [
    "not json", "[1, 2]", "null", "7", "{}", '{"paths": null}', '{"paths": [1]}', '{"servers": [], "paths": {"/items": {"get": {}}}}', '{"servers": [7], "paths": {"/items": {"get": {}}}}',
    '{"servers": [{"url": null}], "paths": {"/items": {"get": null, "post": 7, "x-note": "text", "parameters": []}}}', '{"servers": {"url": "/v1"}, "paths": {"/items": null}}',
    '{"paths": {"/items": {"get": {"responses": null}}}}', '{"paths": {"/items": {"get": {"responses": {"200": {"content": {"application/json": {"schema": {"type": "object", "required": 7}}}}}}}}}',
    '{"servers": [{"url": "http://[broken"}], "paths": {"/items": {"get": {}}}}', '{"servers": [{"url": "http://shop.example:port/"}], "paths": {"/items": {"get": {}}}}', pytest.param("[" * 100_000, id="nested"),
])
def test_no_description_can_crash_a_run(internet, content: str) -> None:
    internet.serve(PUBLIC, "shop.example", routes={"/openapi.json": Response(content, content_type="application/json"), "/items": as_json({})})
    assert all(finding.id.startswith("API-") for finding in run().values())


def test_a_refusal_does_not_repeat_what_an_address_contains(internet) -> None:
    internet.serve(PUBLIC, "shop.example", routes={"/openapi.json": redirect("http://user:SECRET@10.0.0.5/SECRET?key=SECRET"), "/server.json": description("http://user:SECRET@10.0.0.5/SECRET?key=SECRET")})
    texts = [str(run(address)) for address in ("http://user:SECRET@shop.example/openapi.json?key=SECRET", "http://shop.example/openapi.json", "http://shop.example/server.json", "http://10.0.0.5/SECRET?key=SECRET")]
    assert all("API-" in text and "SECRET" not in text for text in texts)


# ----------------------------------------------------------------------
# A run with a prohibited address does not start
# ----------------------------------------------------------------------

@pytest.mark.parametrize("field", ["url", "api_documentation_url", "api_base_url", "jira_webhook_url", "notification_webhooks"])
@pytest.mark.parametrize(("address", "permitted"), [
    ("http://169.254.169.254/", False), ("http://[::ffff:10.0.0.5]/", False), ("http://internal.example/", False), ("http://host.docker.internal:8080/", False), ("file:///etc/hosts", False),
    ("http://localhost:3000/", True), ("http://127.0.0.1:3000/", True), ("http://[::1]:3000/", True), ("https://partner.example/", True),
])
def test_all_configured_addresses_are_judged_before_a_run_starts(internet, field: str, address: str, permitted: bool) -> None:
    internet.serve(PARTNER, "partner.example")
    settings = {"url": "http://localhost:3000/", field: [address] if field == "notification_webhooks" else address}
    if permitted:
        validate_scope(RunRequest(**settings))
    else:
        with pytest.raises((SafetyError, TargetUrlConfigurationError)):
            validate_scope(RunRequest(**settings))
    assert internet.connections == []


def test_the_operator_can_open_a_port_of_the_docker_host(internet, monkeypatch) -> None:
    internet.names["host.docker.internal"] = [["192.168.65.254"]]
    host = internet.serve("192.168.65.254", routes={"/openapi.json": description("http://host.docker.internal:8080/", {"/items": {"get": {}}}), "/items": as_json([])})
    monkeypatch.setenv("QA_ALLOWED_HOST_TARGETS", "host.docker.internal:8080")
    request = RunRequest(url="http://host.docker.internal:8080/", api_documentation_url="http://host.docker.internal:8080/openapi.json")
    validate_scope(request)
    api_smoke_test(request, [])
    assert {("GET", "/openapi.json"), ("GET", "/items")} <= calls(host)
    with pytest.raises(SafetyError):
        validate_scope(RunRequest(url="http://host.docker.internal:9090/"))
