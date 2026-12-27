"""Authorized API discovery, contract smoke testing, latency, auth probe, invalid payloads."""
from __future__ import annotations

import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request

from qa_agent.core.models import Evidence, Finding, PageSnapshot, RunRequest, Severity
from qa_agent.logic.element_semantics import is_prohibited_url, prohibited_operation
from qa_agent.logic.guarded_http import RefusedAddress, guarded_urlopen as urlopen
from qa_agent.logic.safety import changes_permitted_at, is_excluded_path, leads_to_this_computer, resolve_url, same_origin, validate_network_target_safety


_PUBLIC_ENDPOINT_PATTERNS = [
    r"/assets/", r"/i18n/", r"\.json$", r"/languages", r"/products",
    r"/categories", r"/challenges", r"/public/", r"/version", r"/health",
    r"/about", r"/config", r"/status", r"/favicon", r"/manifest",
    r"/swagger", r"/api-docs", r"/openapi", r"/docs",
]

_PROTECTED_ENDPOINT_PATTERNS = [
    r"/admin", r"/user[s]?", r"/profile", r"/account", r"/basket",
    r"/orders", r"/wallet", r"/card", r"/settings", r"/payment",
    r"/internal", r"/private", r"/dashboard", r"/auth/me",
]


def is_expected_public_endpoint(url: str) -> bool:
    from urllib.parse import urlparse
    import re
    path = urlparse(url).path.lower()
    return any(re.search(pat, path) for pat in _PUBLIC_ENDPOINT_PATTERNS)


def is_protected_endpoint(url: str) -> bool:
    from urllib.parse import urlparse
    import re
    path = urlparse(url).path.lower()
    return any(re.search(pat, path) for pat in _PROTECTED_ENDPOINT_PATTERNS)


def discover_api_urls(pages: list[PageSnapshot], target_url: str | None = None) -> list[str]:
    urls = {url for page in pages for url in page.api_urls if url.startswith(("http://", "https://"))}
    if target_url:
        urls = {u for u in urls if same_origin(u, target_url)}
    return sorted(urls)


def api_smoke_test(request: RunRequest, pages: list[PageSnapshot]) -> list[Finding]:
    """Contract checks on discovered same-origin APIs + auth probes + invalid payload probes."""
    findings: list[Finding] = []
    target_base = request.api_base_url or request.url
    local = leads_to_this_computer(target_base, request.run_id)
    # "chosen": the tester entered this server, so it may get the configured headers and writing requests.
    endpoints = [{"url": url, "method": "GET", "schema": None, "chosen": True, "local": local} for url in discover_api_urls(pages, target_base)]

    if request.api_documentation_url:
        described, notes = _described_endpoints(request)
        endpoints.extend(described)
        findings.extend(notes)
    endpoints = [ep for ep in endpoints if not is_prohibited_url(ep["url"]) and not is_excluded_path(ep["url"], request.excluded_paths)]

    # De-duplicate
    seen: set[tuple[str, str]] = set()
    unique: list[dict] = []
    for ep in endpoints:
        key = (ep["url"], ep["method"])
        if key not in seen:
            seen.add(key)
            unique.append(ep)

    for ep in unique[:30]:
        url, method, schema, local = ep["url"], ep["method"], ep["schema"], ep["local"]
        if method != "GET" and not (request.allow_api_mutations and ep["chosen"] and changes_permitted_at(url)):
            continue
        own_headers = request.api_headers if ep["chosen"] else {}

        # ------------------------------------------------------------------
        # Authenticated request
        # ------------------------------------------------------------------
        req_data: bytes | None = None
        if method in {"POST", "PUT", "PATCH"}:
            req_data = json.dumps({"name": "QA Test", "value": "test-data"}).encode()

        t0 = time.perf_counter()
        try:
            req = Request(
                url, data=req_data,
                headers=_headers(own_headers),
                method=method,
            )
            response = urlopen(req, timeout=15, allow_loopback=local)
            body = response.read()
            status = response.status
            content_type = response.headers.get("Content-Type", "")
            latency_ms = (time.perf_counter() - t0) * 1000

            if latency_ms > 2000:
                findings.append(_api_finding(
                    "Slow API response time", Severity.MEDIUM, url,
                    f"{method} response latency was {latency_ms:.0f} ms (threshold: 2000 ms).",
                ))
            if status >= 400:
                findings.append(_api_finding(
                    "API returns an error response", Severity.HIGH, url,
                    f"Received HTTP {status} for {method}.",
                ))
            elif "json" in content_type.lower():
                try:
                    data = json.loads(body.decode("utf-8"))
                    if schema:
                        try:
                            errs = _validate_json_schema(data, schema)
                        except Exception:  # a contract that cannot be evaluated says nothing about the endpoint
                            errs = []
                        if errs:
                            findings.append(_api_finding(
                                "API response schema mismatch", Severity.MEDIUM, url,
                                f"{method} response did not match OpenAPI schema: {', '.join(errs[:5])}.",
                            ))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    findings.append(_api_finding(
                        "API response is not valid JSON", Severity.MEDIUM, url,
                        f"Response advertised JSON but could not be parsed for {method}.",
                    ))
        except RefusedAddress as exc:
            findings.append(_note(
                "API-REDIRECT-INFO", "API redirects to an address that was not opened", f"{method} {url}: {exc.reason}",
                "Check that this redirect is intended. If the destination belongs to the test, enter it as API base address.",
            ))
            continue
        except Exception as exc:
            if isinstance(exc, HTTPError) and exc.code in (401, 403) and not own_headers:
                continue  # refusing a request without credentials is what it should do
            findings.append(_api_finding(
                "API endpoint is unavailable", Severity.HIGH, url,
                f"{method} request failed: {str(exc)[:500]}",
            ))
            continue

        # ------------------------------------------------------------------
        # Auth probe — unauthenticated GET (no cookies / auth headers)
        # ------------------------------------------------------------------
        if method == "GET" and request.security_authorized:
            if is_expected_public_endpoint(url):
                # Public endpoints return 200 by design; not a vulnerability
                pass
            else:
                try:
                    unauth_req = Request(url, headers={"Accept": "application/json"}, method="GET")
                    unauth_resp = urlopen(unauth_req, timeout=10, allow_loopback=local, same_origin_only=True)
                    if unauth_resp.status == 200:
                        body_preview = unauth_resp.read(50_000).decode("utf-8", errors="ignore")
                        has_sensitive_data = any(
                            k in body_preview.lower()
                            for k in ["\"password\"", "\"secret\"", "\"private_key\"", "\"creditcard\""]
                        )
                        is_prot = is_protected_endpoint(url)
                        if has_sensitive_data:
                            findings.append(_api_finding(
                                "API endpoint exposes sensitive data without authentication",
                                Severity.CRITICAL, url,
                                f"Unauthenticated GET to {url} returned HTTP 200 with sensitive data fields in the response body.",
                            ))
                        elif is_prot:
                            if request.api_headers:
                                findings.append(_api_finding(
                                    "Protected API endpoint accessible without authentication",
                                    Severity.HIGH, url,
                                    f"Unauthenticated GET to protected endpoint {url} returned HTTP 200 without requiring credentials.",
                                ))
                            else:
                                findings.append(_api_finding(
                                    "Potentially protected API endpoint accessible without authentication",
                                    Severity.MEDIUM, url,
                                    f"Unauthenticated GET to {url} returned HTTP 200. Review endpoint access policies.",
                                ))
                        else:
                            findings.append(_api_finding(
                                "API endpoint accessible without authentication (review required)",
                                Severity.INFORMATIONAL, url,
                                f"Unauthenticated GET returned HTTP 200. Verify whether {url} is intended to be public.",
                            ))
                except (HTTPError, URLError):
                    pass  # 401/403/network error = auth is enforced
                except Exception:
                    pass

        # ------------------------------------------------------------------
        # Invalid payload probe — POST with malformed JSON
        # ------------------------------------------------------------------
        if method in {"POST", "PUT", "PATCH"} and request.allow_api_mutations:
            try:
                bad_payload = json.dumps({"__invalid__": None, "x" * 500: True}).encode()
                bad_req = Request(
                    url, data=bad_payload,
                    headers=_headers(own_headers),
                    method=method,
                )
                bad_resp = urlopen(bad_req, timeout=10, allow_loopback=local)
                if bad_resp.status >= 500:
                    findings.append(_api_finding(
                        "API returns 5xx on invalid payload", Severity.HIGH, url,
                        f"{method} with an intentionally malformed payload returned "
                        f"HTTP {bad_resp.status}. Server should return 400 Bad Request instead.",
                    ))
            except HTTPError as exc:
                if exc.code >= 500:
                    findings.append(_api_finding(
                        "API returns 5xx on invalid payload", Severity.HIGH, url,
                        f"{method} with malformed payload returned HTTP {exc.code}.",
                    ))
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Authorization boundary — compare accessible endpoints across roles
    # ------------------------------------------------------------------
    if request.security_authorized and request.role_accounts:
        findings.extend(_compare_role_authorization(request, [ep for ep in unique if ep["chosen"]][:10]))
    elif len(request.user_roles) > 1 and request.security_authorized:
        findings.extend(_authorization_boundary_note(request, unique[:5]))

    return findings


def _authorization_boundary_note(request: RunRequest, endpoints: list[dict]) -> list[Finding]:
    """Informational: note that multi-role auth boundary testing requires configured session tokens."""
    if not endpoints:
        return []
    return [Finding(
        "API-AUTHZ-INFO",
        "Multi-role API authorization boundary testing required",
        Severity.INFORMATIONAL, "P2", "api",
        ["Configure session cookies/tokens per user role", "Compare endpoint responses across roles"],
        "Each role can only access endpoints permitted by its authorization policy.",
        f"{len(request.user_roles)} roles configured ({', '.join(request.user_roles[:3])}). "
        "Automated cross-role comparison requires per-role session tokens; "
        "configure them in a future run with role-specific credentials.",
        "Without per-role session tokens the agent cannot perform automated authorization boundary testing.",
        "Provide role-specific credentials in separate run requests to automate this check.",
        [],
    )]


def _headers(extra: dict[str, str]) -> dict[str, str]:
    """Build API request headers without ever serialising credentials into reports."""
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    headers.update({str(k): str(v) for k, v in extra.items()})
    return headers


def _compare_role_authorization(request: RunRequest, endpoints: list[dict]) -> list[Finding]:
    """Compare actual HTTP results for each explicitly configured authorised account."""
    findings: list[Finding] = []
    if len(request.role_accounts) < 2:
        return _authorization_boundary_note(request, endpoints)
    for endpoint in endpoints:
        if endpoint["method"] != "GET":
            continue
        statuses: dict[str, int] = {}
        for account in request.role_accounts:
            headers = _headers(account.api_headers)
            try:
                with urlopen(Request(endpoint["url"], headers=headers, method="GET"), timeout=10, allow_loopback=endpoint["local"], same_origin_only=True) as response:
                    statuses[account.role] = response.status
            except HTTPError as exc:
                statuses[account.role] = exc.code
            except Exception:
                statuses[account.role] = 0
        allowed = [role for role, status in statuses.items() if 200 <= status < 300]
        denied = [role for role, status in statuses.items() if status in {401, 403}]
        if not denied:
            findings.append(_api_finding(
                "Authorization boundary not enforced across configured roles", Severity.HIGH, endpoint["url"],
                f"All configured roles were allowed: {', '.join(allowed)}. Statuses: {statuses}.",
            ))
    return findings


# ---------------------------------------------------------------------------
# OpenAPI spec parser
# ---------------------------------------------------------------------------

def _described_endpoints(request: RunRequest) -> tuple[list[dict], list[Finding]]:
    """The operations of the configured API description, and what the tester should know about it.

    The description is outside content that may name any server. The network rule decides whether that server is
    asked at all. Configured headers and writing requests go to it only if the tester entered it as well: as website,
    as API base address, or as the host of the description, provided the description names that host itself.
    """
    address = request.api_documentation_url or ""
    try:
        with urlopen(address, timeout=15, allow_loopback=leads_to_this_computer(address, request.run_id)) as response:
            description, source = json.loads(response.read()), response.url
        paths = description["paths"].items()
    except (OSError, ValueError) as exc:
        reason = "it is not valid JSON" if isinstance(exc, ValueError) else str(getattr(exc, "reason", "") or exc)
        return [], [_unread(reason)]
    except (LookupError, TypeError, AttributeError, RecursionError):
        return [], [_unread("it does not list any paths the way OpenAPI does")]

    named = _named_server(description)
    root = request.api_base_url or (resolve_url(source, named) if named else resolve_url(request.url, "/"))
    entered = [request.url, request.api_base_url or "", address if re.match(r"(?i)https?:", named) else ""]
    chosen = any(same_origin(root, known) for known in entered)
    local = leads_to_this_computer(root if chosen else request.url, request.run_id)
    permitted, why = validate_network_target_safety(root, local)
    if not permitted:
        return [], [_note(
            "API-SERVER-INFO", "The server in the API description was not tested", f"The description names a server that is not opened: {why}.",
            "Enter the address of the system under test as API base address.",
        )]
    root = urlsplit(root)._replace(query="", fragment="").geturl().rstrip("/")

    endpoints: list[dict] = []
    left_out: list[str] = []
    for path, operations in paths:
        if not isinstance(operations, dict) or "{" in path:
            continue
        for method, operation in operations.items():
            method = method.upper()
            if method not in {"GET", "POST", "PUT", "DELETE", "PATCH"} or not isinstance(operation, dict):
                continue
            reason = method != "GET" and prohibited_operation(method, path, f"{operation.get('operationId') or ''} {operation.get('summary') or ''}")
            if reason:
                left_out.append(f"{method} {path} ({reason})")
                continue
            endpoints.append({"url": f"{root}/{path.lstrip('/')}", "method": method, "schema": _success_schema(operation), "chosen": chosen, "local": local})

    notes = []
    if not chosen and endpoints:
        notes.append(_note(
            "API-SERVER-INFO", "The API description names a server of its own",
            f"{urlsplit(root).scheme}://{urlsplit(root).netloc} is neither the website nor the API base address. It got reading requests without the configured headers, and nothing was written there.",
            "Enter it as API base address if it belongs to this test.",
        ))
    if left_out and request.allow_api_mutations:
        notes.append(_note(
            "API-WRITE-INFO", "Some writing API operations were not called",
            f"Their effect may be irreversible or reach beyond the test system: {', '.join(left_out[:10])}{f' and {len(left_out) - 10} more' if len(left_out) > 10 else ''}.",
            "Test these operations by hand on an isolated system.",
        ))
    return endpoints, notes


def _named_server(description: dict) -> str:
    try:
        return str(description["servers"][0]["url"] or "").strip()
    except (LookupError, TypeError):
        return ""


def _success_schema(operation: dict) -> dict | None:
    try:
        responses = operation["responses"]
        schema = (responses.get("200") or responses.get("201") or responses["default"])["content"]["application/json"]["schema"]
    except (LookupError, TypeError, AttributeError):
        return None
    return schema if isinstance(schema, dict) else None


# ---------------------------------------------------------------------------
# JSON schema validator
# ---------------------------------------------------------------------------

def _validate_json_schema(data: object, schema: dict) -> list[str]:
    errors: list[str] = []
    t = schema.get("type")
    if t == "object":
        if not isinstance(data, dict):
            errors.append(f"expected dict, got {type(data).__name__}"); return errors
        for k in schema.get("required", []):
            if k not in data:
                errors.append(f"missing required property: '{k}'")
        for k, v in (data if isinstance(data, dict) else {}).items():
            if k in schema.get("properties", {}):
                for e in _validate_json_schema(v, schema["properties"][k]):
                    errors.append(f"property '{k}': {e}")
    elif t == "array":
        if not isinstance(data, list):
            errors.append(f"expected list, got {type(data).__name__}"); return errors
        for idx, item in enumerate(data):
            for e in _validate_json_schema(item, schema.get("items", {})):
                errors.append(f"index {idx}: {e}")
    elif t == "string":
        if not isinstance(data, str):
            errors.append(f"expected string, got {type(data).__name__}")
    elif t in ("integer", "number"):
        if not isinstance(data, (int, float)) or (t == "integer" and isinstance(data, float) and not data.is_integer()):
            errors.append(f"expected {t}, got {type(data).__name__}")
    elif t == "boolean":
        if not isinstance(data, bool):
            errors.append(f"expected boolean, got {type(data).__name__}")
    return errors


def _note(finding_id: str, title: str, actual: str, advice: str) -> Finding:
    return Finding(
        finding_id, title, Severity.INFORMATIONAL, "P3", "api", ["Read the configured API description"],
        "The API is tested on the servers the tester entered.", actual,
        "An API description or a redirect may name any server, so HINSHO does not follow it everywhere.", advice, [], is_bug=False,
    )


def _unread(reason: str) -> Finding:
    return _note("API-DOC-INFO", "The API description could not be read", f"No operation was taken from it: {reason}.", "Check the address. The description has to be OpenAPI in JSON format.")


def _api_finding(title: str, severity: Severity, url: str, actual: str) -> Finding:
    return Finding(
        f"API-{abs(hash((title, url, actual))) % 100000:05d}",
        title, severity, "P1" if severity in {Severity.CRITICAL, Severity.HIGH} else "P2",
        "api", [f"Send authorized request to {url}"],
        "Endpoint returns an authenticated, valid response within its contract.",
        actual,
        "The API endpoint, authentication policy, or response implementation may be misconfigured.",
        "Inspect endpoint logs and contract tests; add a regression assertion.",
        [Evidence("network", detail=url)],
    )
