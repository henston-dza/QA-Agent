"""Network-level safety interceptor and structured browser telemetry.

Extracted from ``workflow_execution_engine`` (which re-exports it) and strengthened:

* every hop of a redirect chain is validated, not only the first one, and read the way a browser reads it;
* Chromium also asks before every redirect it follows itself, because a server may answer it differently;
* what could not be fetched for this check is left to the browser only if the browser cannot be misled either;
* the address that really answered is judged as well, so a name that changes its mind shows nothing;
* pop-up windows inherit the same guard, because routing is installed on the context;
* cross-origin WebSockets are refused, and a message that names a change needs the same permission as a writing request;
* functions whose requests pass no such check, such as shared workers and preloading, are not offered to the website;
* sites that load styles, scripts, fonts or images from a CDN can be rendered when the caller
  opts in to passive cross-origin resources. Those requests are still SSRF-validated, and
  cross-origin documents, ``fetch``/XHR and beacons stay blocked;
* everything the browser reports is recorded as an attributed :class:`RuntimeEvent`, so faults
  caused by our own blocking are never mistaken for application defects.
"""
from __future__ import annotations

import html
import json
import re
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from typing import Any, ContextManager, Iterable, Iterator
from urllib.parse import urlparse
from urllib.request import getproxies, proxy_bypass

from qa_agent.core.redaction import redact_text
from qa_agent.core.site_models import RuntimeEvent
from qa_agent.logic.element_semantics import announced_operations, announces_change, prohibited_request, sets_password
from qa_agent.logic.safety import (
    SafetyError,
    changes_permitted_at,
    has_fixed_address,
    is_excluded_path,
    is_host_gateway,
    leads_to_this_computer,
    normal_path,
    permitted_addresses,
    resolve_url,
    same_origin,
    validate_network_target_safety,
)

# What every guarded browser context needs: service workers answer requests outside page routing and would bypass the guard.
CONTEXT_OPTIONS: dict[str, Any] = {"service_workers": "block", "accept_downloads": False}

# The requests of these functions bypass page routing as well. Websites have to manage without them, since not every browser
# offers them. Preloading rules would open links that nobody has clicked, including the one for signing out.
_UNCHECKED_FUNCTIONS = ("SharedWorker", "fetchLater", "WebSocketStream", "WebTransport", "RTCPeerConnection", "webkitRTCPeerConnection")
_ONLY_CHECKED_REQUESTS = """(() => {
    for (const name of %s) delete window[name];
    const rules = 'script[type="speculationrules"]';
    new MutationObserver(changes => {
        for (const change of changes) for (const node of change.addedNodes) {
            if (node.nodeType === 1) for (const script of node.matches(rules) ? [node] : node.querySelectorAll(rules)) script.remove();
        }
    }).observe(document, {childList: true, subtree: true});
})()""" % json.dumps(_UNCHECKED_FUNCTIONS)
_LACKS_FUNCTION = re.compile(rf"\b(?:{'|'.join(_UNCHECKED_FUNCTIONS)})\b.*(?:not defined|undefined|not a (?:constructor|function)|can't find variable)", re.IGNORECASE)

DANGEROUS_ROUTE_PATTERNS = [
    re.compile(r"(?i)/(?:log[_-]?out|sign[_-]?out|exit)(?:[/?#]|$)"),
    re.compile(r"(?i)/(?:delete|destroy|purge|remove|terminate)[_-]?(?:account|user|profile)?(?:[/?#]|$)"),
    re.compile(r"(?i)/(?:reset[_-]?password|update[_-]?credentials)(?:[/?#]|$)"),
    re.compile(r"(?i)/admin/(?:drop|delete|shutdown|system)(?:[/?#]|$)"),
]

MUTATING_METHODS = ("POST", "PUT", "DELETE", "PATCH")
PASSIVE_RESOURCE_TYPES = frozenset({"stylesheet", "script", "image", "font", "media"})
_DATA_RESOURCE_TYPES = frozenset({"xhr", "fetch"})
_REDIRECT_INSPECTED_TYPES = ("document", "subdocument", "xhr", "fetch", "script", "other")
MAX_REDIRECT_HOPS = 10
# What the browser would have reported if it had tried itself.
_FAILURES = (
    ("ECONNREFUSED", "connectionrefused"), ("ENOTFOUND", "namenotresolved"), ("EAI_AGAIN", "namenotresolved"), ("ECONNRESET", "connectionreset"),
    ("socket hang up", "connectionreset"), ("EPIPE", "connectionreset"), ("ETIMEDOUT", "timedout"), ("Timeout", "timedout"),
    ("EHOSTUNREACH", "addressunreachable"), ("ENETUNREACH", "addressunreachable"),
)


# What the tester asks for by name: signing in with given credentials, signing out, deleting a record that the test
# created or that a workflow declares, and a new password that a workflow declares.
SIGN_IN, SIGN_OUT, DELETION, NEW_PASSWORD = "sign-in", "sign-out", "deletion", "new password"
_ROUTES_OF = {SIGN_OUT: DANGEROUS_ROUTE_PATTERNS[0], DELETION: DANGEROUS_ROUTE_PATTERNS[1], NEW_PASSWORD: DANGEROUS_ROUTE_PATTERNS[2]}
_REASONS_OF = {SIGN_OUT: ("ends the session",), DELETION: ("deletes data", "destructive or irreversible"), NEW_PASSWORD: ("changes a password",)}
_OF_A_SESSION = re.compile(r"(?i)session|token|auth|(?:log|sign)[-_]?(?:in|out)")


def is_dangerous_route(url: str, purposes: Iterable[str] = ()) -> bool:
    """Whether an address announces that opening it ends a session or destroys something, however it is written."""
    forms, granted = (url, normal_path(urlparse(url).path)), [_ROUTES_OF.get(purpose) for purpose in purposes]
    return any(pattern.search(form) for pattern in DANGEROUS_ROUTE_PATTERNS if pattern not in granted for form in forms)


def _is_refusal(message: str) -> bool:
    return any(sign in message for sign in ("ERR_BLOCKED_BY_CLIENT", "ERR_BLOCKED_BY_LOCAL_NETWORK_ACCESS_CHECKS", "blocked by Playwright"))


def was_given_up(failure: str) -> bool:
    """Whether a request ended because its page was left or took it back. That is no failure of the website."""
    return any(sign in failure for sign in ("ERR_ABORTED", "NS_BINDING_ABORTED", "cancelled"))


def _uses_proxy(url: str) -> bool:
    """Whether the operator's system reaches this address through a proxy, which only the browser itself knows how to use."""
    parsed, proxies = urlparse(url), getproxies()
    return (parsed.scheme in proxies or "all" in proxies) and not proxy_bypass(parsed.hostname or "")


def _failure_code(error: Exception) -> str:
    return next((code for sign, code in _FAILURES if sign in str(error)), "failed")


class WorkflowNetworkInterceptor:
    """Network-level request interceptor enforcing origin, metadata, route, and mutation safety in Playwright."""

    METADATA_HOSTS = ("169.254.169.254", "metadata.google.internal")

    def __init__(
        self,
        base_url: str = "",
        allow_mutations: bool = False,
        allow_passive_cross_origin: bool = False,
        allowed_origins: Iterable[str] = (),
        excluded_paths: Iterable[str] = (),
        allow_loopback: bool | None = None,
    ) -> None:
        self.base_url = base_url
        # Only the test of a local website may reach this computer. A run decides that once and passes it on.
        self.allow_loopback = (not base_url or leads_to_this_computer(base_url)) if allow_loopback is None else allow_loopback
        self.allow_mutations = allow_mutations
        self.allow_passive_cross_origin = allow_passive_cross_origin
        self.allowed_origins = tuple(o for o in allowed_origins if o)
        self.excluded_paths = tuple(excluded_paths)
        self.certificates_count = True  # whether the browser refuses a server that cannot prove its name
        self.purposes: tuple[str, ...] = ()  # what the whole session is for, such as a test that signs out
        self.blocked_requests: list[dict[str, Any]] = []
        self.refused: set[str] = set()
        self.allowed_requests: list[dict[str, Any]] = []
        self.failed_5xx_responses: list[str] = []
        self.client_4xx_responses: list[str] = []
        self.aborted_network_requests: list[str] = []
        self.console_errors: list[str] = []
        self.events: list[RuntimeEvent] = []
        self.document_status: dict[str, int] = {}
        self.document_redirects: dict[str, str] = {}
        self.last_document_status: int | None = None
        self._pending: set[int] = set()
        self._grant: dict[str, Any] | None = None
        self._sequence = 0

    # ------------------------------------------------------------------
    # Policy
    # ------------------------------------------------------------------

    def is_first_party(self, url: str) -> bool:
        if not self.base_url or not url:
            return True
        url = re.sub(r"^ws", "http", url)
        return same_origin(url, self.base_url) or any(same_origin(url, o) for o in self.allowed_origins)

    @contextmanager
    def authorize_submissions(self, *purposes: str, limit: int = 4) -> Iterator[None]:
        """Permit a few same-origin POSTs for something the user explicitly asked for, and what belongs to it.

        Used for signing in with credentials the user supplied. Payments, destructive routes, other methods and other
        origins stay blocked, and the permission ends with the block. Signing out and deleting a record of one's own
        open the addresses that belong to them, and only there a question whether to go on is answered with yes.
        """
        self._grant = {"purposes": purposes, "remaining": limit}
        try:
            yield
        finally:
            self._grant = None

    @property
    def _purposes(self) -> tuple[str, ...]:
        return (*self.purposes, *(self._grant["purposes"] if self._grant else ()))

    def is_permitted(self, candidate_url: str, method: str = "GET", resource_type: str = "", body: str = "") -> tuple[bool, str]:
        """Decide whether a request may leave the browser."""
        lowered = candidate_url.lower()
        # 1. Dangerous protocols
        if lowered.startswith(("javascript:", "file:", "vbscript:")):
            return False, f"Dangerous scheme '{candidate_url}'"

        # 2. Allow inert browser internal URLs / data URIs
        if lowered.startswith(("data:image", "about:blank")):
            return True, ""
        if lowered.startswith(("data:", "blob:")) and resource_type in (PASSIVE_RESOURCE_TYPES | _DATA_RESOURCE_TYPES):
            return True, ""

        # 3. Cloud metadata, private network, and host-gateway security check
        ok_net, net_reason = validate_network_target_safety(candidate_url, self.allow_loopback)
        if not ok_net:
            return False, net_reason

        # 4. Same-origin enforcement, with an opt-in for passive resources
        if self.base_url and not self.is_first_party(candidate_url):
            if not (self.allow_passive_cross_origin and method == "GET" and resource_type in PASSIVE_RESOURCE_TYPES):
                return False, f"Cross-origin request to '{candidate_url}' prohibited"

        # 5. Destructive same-origin endpoints
        if resource_type not in ("stylesheet", "image", "font", "media") and is_dangerous_route(candidate_url, self._purposes):
            return False, f"Destructive route '{candidate_url}' prohibited"

        # 6. Addresses the tester put out of bounds
        if self.excluded_paths and self.is_first_party(candidate_url) and is_excluded_path(candidate_url, self.excluded_paths):
            return False, f"'{candidate_url}' was excluded from this test"

        # 7. Mutating HTTP methods need permission, or belong to something that the tester asked for by name
        if method in MUTATING_METHODS:
            may_change = self.allow_mutations and changes_permitted_at(candidate_url)
            granted = not may_change and self._is_granted(method, resource_type)
            if not may_change and not granted:
                return False, f"Mutating HTTP {method} prohibited " + ("outside QA_MUTATION_TARGETS" if self.allow_mutations else "without allow_mutations=True")

            # 8. What stays forbidden even then: payments, deletions, new passwords
            reason = prohibited_request(method, candidate_url, body)
            if reason and not self._asked_for(reason, candidate_url):
                return False, f"{method} to '{candidate_url}' prohibited, it is never automated: {reason}"
            if granted:
                self._grant["remaining"] -= 1

        return True, ""

    def _asked_for(self, reason: str, url: str) -> bool:
        """Whether something that is never automated belongs to what the tester asked for by name, and only to that."""
        if any(reason in _REASONS_OF.get(purpose, ()) for purpose in self._purposes):
            return True
        if reason == "deletes data":  # signing out may delete the session
            return SIGN_OUT in self._purposes and _OF_A_SESSION.search(normal_path(urlparse(url).path)) is not None
        return reason == "changes a password" and SIGN_IN in self._purposes and not sets_password(url)  # the second step of a sign-in

    def _is_granted(self, method: str, resource_type: str) -> bool:
        methods = ("POST", "DELETE") if SIGN_OUT in self._purposes else ("POST",)
        return bool(self._grant) and self._grant["remaining"] > 0 and method in methods and resource_type in ("document", "xhr", "fetch")

    # ------------------------------------------------------------------
    # Telemetry
    # ------------------------------------------------------------------

    def _record(self, kind: str, message: str, **kwargs: Any) -> RuntimeEvent:
        self._sequence += 1
        event = RuntimeEvent(
            kind=kind, message=redact_text(str(message))[:600], sequence=self._sequence,
            timestamp=datetime.now(timezone.utc).isoformat(), **kwargs,
        )
        self.events.append(event)
        return event

    def mark(self) -> int:
        """Return a position that :meth:`events_since` accepts."""
        return self._sequence

    def events_since(self, mark: int) -> list[RuntimeEvent]:
        return [e for e in self.events if e.sequence > mark]

    def prevented_since(self, mark: int) -> str:
        """Why a page or a data request of the website was refused since then, so that what followed cannot be judged."""
        return next((
            e.message for e in self.events_since(mark)
            if e.kind == "policy_block" and (e.resource_type == "document" or (e.first_party and e.resource_type in (*_DATA_RESOURCE_TYPES, "websocket")))
        ), "")

    def pending_data_requests(self) -> int:
        return len(self._pending)

    def _block(self, url: str, method: str, reason: str, page_url: str, resource_type: str) -> None:
        self.blocked_requests.append({"url": url, "method": method, "reason": reason, "prevented": True})
        self._record(
            "policy_block", reason, url=url, page_url=page_url, method=method, resource_type=resource_type,
            first_party=self.is_first_party(url), policy_related=True,
        )

    # ------------------------------------------------------------------
    # Routing
    # ------------------------------------------------------------------

    def _is_fetched_here(self, url: str, resource_type: str) -> bool:
        """Whether the guard fetches a resource itself and sees a redirect and the server before the browser does.

        Pictures, styles and fonts stay with the browser, which loads a few at a time. The exception are those on
        another port of this computer: Chromium does not load them for a page that the guard has handed to it.
        """
        if not url.startswith(("http://", "https://")):
            return False
        return resource_type in _REDIRECT_INSPECTED_TYPES or (
            resource_type in ("stylesheet", "image", "font") and not self.is_first_party(url) and leads_to_this_computer(url)
        )

    @staticmethod
    def _opened_by_the_site(request: Any) -> bool:
        try:
            return not getattr(request.frame.page, "_qa_net_interceptor_attached", False)
        except Exception:
            return True  # the first request of a pop-up comes before its page exists

    @staticmethod
    def _checks_hops(request: Any) -> bool:
        try:
            return getattr(request.frame.page, "_qa_checks_hops", False) is True
        except Exception:
            return False

    def _watch_hops(self, page: Any) -> None:
        """Make Chromium ask before each redirect it follows by itself. Other browsers offer nothing comparable."""
        try:
            session = page.context.new_cdp_session(page)
            session.on("Fetch.requestPaused", lambda event: self._judge_hop(session, page, event))
            session.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
            page._qa_checks_hops = True
        except Exception:
            pass

    def _judge_hop(self, session: Any, page: Any, event: dict[str, Any]) -> None:
        request, answer, details = event["request"], "Fetch.continueRequest", {"requestId": event["requestId"]}
        if event.get("redirectedRequestId"):
            url, method, kind = request["url"], request["method"], event.get("resourceType", "").lower()
            allowed, reason = self.is_permitted(url, method, kind)
            if allowed and not self.is_first_party(url) and leads_to_this_computer(url):
                allowed, reason = False, "it leads to another service of this computer"
            if not allowed:
                self._block(url, "REDIRECT", f"Blocked redirect to '{url}': {reason}", getattr(page, "url", ""), kind)
                answer, details = "Fetch.failRequest", {**details, "errorReason": "BlockedByClient"}
        try:
            session.send(answer, details)
        except Exception:
            pass  # the page was closed meanwhile

    def _may_ask_again(self, request: Any, url: str) -> bool:
        """Whether the browser may try itself what could not be fetched here, so that nothing is known about the answer.

        It must stop at redirects, and the name must not lead somewhere else by now: a fixed address needs no
        lookup, a certificate proves the server, and a proxy looks names up itself.
        """
        proven = self.certificates_count and url.startswith("https://")
        return self._checks_hops(request) and (proven or has_fixed_address(url) or _uses_proxy(url))

    @staticmethod
    def _fetch(route: Any, repeatable: bool, **changes: Any) -> Any:
        """Fetch without following redirects. A GET is tried twice, because a server may drop a kept connection just when it is used again."""
        try:
            return route.fetch(max_redirects=0, **changes)
        except Exception as exc:
            if not repeatable or _failure_code(exc) != "connectionreset":
                raise
            return route.fetch(max_redirects=0, **changes)

    @staticmethod
    def _without_body(request: Any) -> dict[str, Any]:
        """What a browser leaves out when it follows a redirect with GET: the data of the form, such as a password."""
        if str(getattr(request, "method", "GET")).upper() == "GET":
            return {}
        described = ("content-type", "content-length", "content-encoding", "content-language", "content-location", "origin")
        return {"post_data": b"", "headers": {name: value for name, value in request.headers.items() if name.lower() not in described}}

    def _wrong_server(self, url: str, response: Any) -> str:
        """Why the server that answered must not be shown, although its name was permitted a moment ago."""
        try:
            server = response.server_addr() or {}
            address, port = server["ipAddress"], int(server["port"])
        except Exception:
            return ""  # unknown to this version of Playwright
        if is_host_gateway(url) or not isinstance(address, str):
            return ""
        try:
            permitted_addresses(address, port, self.allow_loopback)
        except SafetyError as exc:
            return str(exc)
        return ""

    def _follow_redirects(self, route: Any, url: str, response: Any, resource_type: str) -> tuple[str, str]:
        """Walk a redirect chain without the browser. Returns ``(refused_url, reason)`` or empty strings."""
        current = url
        for _ in range(MAX_REDIRECT_HOPS):
            wrong = self._wrong_server(current, response)
            if wrong:
                return current, f"Answer of '{current}' refused: {wrong}"
            if not 300 <= response.status < 400:
                return "", ""
            location = response.headers.get("location", "")
            if not location:
                return "", ""
            target = resolve_url(current, location)
            allowed, reason = self.is_permitted(target, "GET", resource_type)
            if not allowed:
                return target, f"Blocked redirect from '{current}' -> '{target}': {reason}"
            if response.status in (307, 308) and getattr(route.request, "method", "GET").upper() != "GET":
                return "", ""  # replaying a mutating request just to look ahead would duplicate it
            current = target
            response = self._fetch(route, True, url=target, method="GET", **self._without_body(route.request))
        return current, f"Blocked redirect from '{url}': more than {MAX_REDIRECT_HOPS} hops"

    def _handle_route(self, route: Any, request: Any = None) -> None:
        request = request if request is not None else getattr(route, "request", None)
        url = getattr(request, "url", "")
        method = str(getattr(request, "method", "GET")).upper()
        resource_type = getattr(request, "resource_type", "document")
        resource_type = resource_type if isinstance(resource_type, str) else "document"
        page_url = self._page_url(request)

        allowed, reason = self.is_permitted(url, method, resource_type, self._body(request) if method in MUTATING_METHODS else "")
        if not allowed:
            self._block(url, method, reason, page_url, resource_type)
            self.refused.add(url)
            self._abort(route)
            return

        # Inspect HTTP 3xx redirects before Chromium follows them natively
        if hasattr(route, "fetch") and self._is_fetched_here(url, resource_type):
            response, failure = None, "failed"
            try:
                response = self._fetch(route, method == "GET")
            except Exception as exc:
                failure = _failure_code(exc)
            if response is not None:
                try:
                    refused, why = self._follow_redirects(route, url, response, resource_type)
                except Exception as exc:
                    # An unreachable later hop cannot be shown to be safe.
                    refused, why = url, f"Blocked redirect from '{url}': chain could not be validated ({exc.__class__.__name__})"
                if refused:
                    self._block(refused, "REDIRECT", why, page_url, resource_type)
                    self.refused.add(url)
                    self._abort(route)
                    return
                self.allowed_requests.append({"url": url, "method": method})
                if "speculationrules" in str(response.headers.get("content-type", "")).lower():
                    self._abort(route)  # a list of links to open in advance, which the website named in a header
                    return
                answer: dict[str, Any] = {"response": response}
                location = response.headers.get("location", "") if response.status in (301, 302, 303) else ""
                if location and resource_type == "document" and self._opened_by_the_site(request):
                    # Nobody can stop a pop-up at a redirect. It gets a page that moves on instead, so each step comes back here.
                    onward = html.escape(resolve_url(url, location))
                    answer = {"content_type": "text/html; charset=utf-8", "body": f'<meta http-equiv="refresh" content="0;url={onward}">'}
                try:
                    route.fulfill(**answer)
                except Exception:
                    pass
                return
            if method in MUTATING_METHODS:
                # The request may already have reached the server; never send it a second time.
                self._record("request_failed", f"{method} did not complete", url=url, page_url=page_url, method=method, resource_type=resource_type)
                self._abort(route, "failed")
                return
            if not self._may_ask_again(request, url):
                self._abort(route, failure)
                return

        # Approved request (or mock route without fetch)
        self.allowed_requests.append({"url": url, "method": method})
        try:
            route.continue_()
        except Exception:
            pass

    @staticmethod
    def _abort(route: Any, code: str = "blockedbyclient") -> None:
        try:
            route.abort(code)
        except Exception:
            pass

    @staticmethod
    def _body(request: Any) -> str:
        try:
            raw = request.post_data_buffer
            return raw[:20_000].decode("utf-8", "replace") if isinstance(raw, bytes) else ""
        except Exception:
            return ""

    @staticmethod
    def _page_url(request: Any) -> str:
        try:
            url = request.frame.page.url
            return url if isinstance(url, str) else ""
        except Exception:
            return ""

    def _pass_on(self, server: Any, url: str, message: Any) -> None:
        """Judge a message by the operation it names. One that names nothing, or is not text, cannot be judged and passes."""
        may_change = self.allow_mutations and changes_permitted_at(url)
        for operation in announced_operations(message) if isinstance(message, str) else ():
            never = prohibited_request("POST", f"/{operation}")
            if never and not self._asked_for(never, url):
                self._block(url, "WEBSOCKET", f"WebSocket message '{operation}' prohibited, it is never automated: {never}", "", "websocket")
                return
            if not may_change and announces_change(operation):
                self._block(url, "WEBSOCKET", f"WebSocket message '{operation}' prohibited " + ("outside QA_MUTATION_TARGETS" if self.allow_mutations else "without allow_mutations=True"), "", "websocket")
                return
        server.send(message)

    def _handle_web_socket(self, ws: Any) -> None:
        url = re.sub(r"^ws", "http", ws.url, count=1)
        allowed, reason = self.is_permitted(url, "GET", "websocket")
        if allowed:
            server = ws.connect_to_server()
            ws.on_message(lambda message: self._pass_on(server, url, message))
            return
        self._block(ws.url, "WEBSOCKET", reason, "", "websocket")
        # A socket that is never connected sends nothing. Playwright runs this handler on its event
        # loop, where the blocking close() would wait for itself forever, so closing is only scheduled.
        try:
            closing = ws._loop.create_task(ws._impl_obj.close(1008, "blocked by policy"))
            closing.add_done_callback(lambda task: task.cancelled() or task.exception())
        except AttributeError:
            pass

    def attach_context(self, context: Any) -> None:
        """Guard every page of a browser context, including pop-ups opened later.

        An error is passed on to the caller, because a page that is opened without the guard could reach anything.
        """
        if context is None or getattr(context, "_qa_net_interceptor", None) is self:
            return
        if hasattr(context, "route"):
            context.route("**/*", self._handle_route)
        if hasattr(context, "route_web_socket"):
            context.route_web_socket("**/*", self._handle_web_socket)
        if hasattr(context, "add_init_script"):
            context.add_init_script(_ONLY_CHECKED_REQUESTS)
        if hasattr(context, "on"):
            context.on("page", self._listen)
        context._qa_net_interceptor = self

    def attach(self, page: Any) -> None:
        """Register preventive route handler and telemetry listeners on live Playwright page. Errors are passed on, as above."""
        if page is None or getattr(page, "_qa_net_interceptor_attached", False):
            return
        context = getattr(page, "context", None)
        guarded = getattr(context, "_qa_net_interceptor", None) is self
        if not guarded:
            if hasattr(page, "route"):
                page.route("**/*", self._handle_route)
            self.attach_context(context)
        self._listen(page)
        page._qa_net_interceptor_attached = True
        page._qa_net_interceptor = self
        self._watch_hops(page)

    @classmethod
    def attached_to(cls, page: Any) -> "WorkflowNetworkInterceptor | None":
        """Return the interceptor already guarding a page, so its telemetry is not lost."""
        current = getattr(page, "_qa_net_interceptor", None)
        return current if isinstance(current, cls) else None

    def _listen(self, page: Any) -> None:
        if not hasattr(page, "on") or getattr(page, "_qa_net_listening", None) is self:
            return
        try:
            page._qa_net_listening = self
        except Exception:
            pass
        page.on("response", self._on_response)
        page.on("request", self._on_request)
        page.on("requestfinished", lambda r: self._pending.discard(id(r)))
        page.on("requestfailed", self._on_requestfailed)
        page.on("console", self._on_console)
        page.on("pageerror", lambda err: self._on_pageerror(page, err))
        page.on("dialog", lambda d: self._on_dialog(page, d))

    def _on_request(self, request: Any) -> None:
        try:
            if request.resource_type in _DATA_RESOURCE_TYPES:
                self._pending.add(id(request))
            # The browser follows redirects itself. If a server changes its mind after the chain was validated
            # and the browser did not ask, prevention is no longer possible, so the violation is at least recorded.
            if request.redirected_from is not None:
                if request.resource_type == "document":
                    self.document_redirects[request.redirected_from.url] = request.url
                if self._checks_hops(request):
                    return
                allowed, reason = self.is_permitted(request.url, "GET", request.resource_type)
                if not allowed:
                    self._block(request.url, "REDIRECT", f"Redirect target changed after validation: {reason}", self._page_url(request), request.resource_type)
        except Exception:
            pass

    def _on_response(self, resp: Any) -> None:
        try:
            status = getattr(resp, "status", 200)
            url = getattr(resp, "url", "")
            request = getattr(resp, "request", None)
            resource_type = getattr(request, "resource_type", "") if request is not None else ""
            if resource_type == "document":
                is_main = True
                try:
                    is_main = request.frame.parent_frame is None
                except Exception:
                    pass
                if is_main and not 300 <= status < 400:
                    self.document_status[url] = status
                    self.last_document_status = status
            if status >= 500:
                self.failed_5xx_responses.append(f"{status}: {url}")
            elif 400 <= status < 500:
                self.client_4xx_responses.append(f"{status}: {url}")
            if status >= 400 and not urlparse(url).path.endswith("/favicon.ico"):
                self._record(
                    "http_error", f"HTTP {status}", url=url, status=status, resource_type=str(resource_type),
                    method=str(getattr(request, "method", "GET")), page_url=self._page_url(request), first_party=self.is_first_party(url),
                )
        except Exception:
            pass

    def _on_requestfailed(self, req: Any) -> None:
        try:
            self._pending.discard(id(req))
            url = getattr(req, "url", "")
            failure = getattr(req, "failure", None)
            err_text = str(failure) if failure else "aborted"
            self.aborted_network_requests.append(f"{url} ({err_text})")
            if _is_refusal(err_text) or was_given_up(err_text) or urlparse(url).path.endswith("/favicon.ico"):
                return
            self._record(
                "request_failed", err_text, url=url, method=str(getattr(req, "method", "GET")),
                resource_type=str(getattr(req, "resource_type", "")), page_url=self._page_url(req), first_party=self.is_first_party(url),
            )
        except Exception:
            pass

    def _on_console(self, msg: Any) -> None:
        try:
            if getattr(msg, "type", "") != "error":
                return
            text = str(getattr(msg, "text", ""))
            if _is_refusal(text):
                return
            self.console_errors.append(text)
            if text.startswith("Failed to load resource"):
                return  # the response or requestfailed handler already recorded the cause
            location = getattr(msg, "location", None)
            source = location.get("url", "") if isinstance(location, dict) else ""
            page_url = getattr(getattr(msg, "page", None), "url", "")
            self._record(
                "console_error", text, url=source, page_url=page_url if isinstance(page_url, str) else "",
                first_party=self.is_first_party(source) if source.startswith("http") else True, policy_related=self._caused_by_policy(text),
            )
        except Exception:
            pass

    def explains(self, message: str) -> bool:
        """Whether something the browser reports was caused by this guard and says nothing about the website."""
        return _is_refusal(message) or self._caused_by_policy(message)

    def _caused_by_policy(self, message: str) -> bool:
        """Whether a script failure is the consequence of a request that this guard refused, or of a function that it took away."""
        if _LACKS_FUNCTION.search(message):
            return True
        if not re.search(r"failed to fetch|networkerror|network error|load failed|failed to load|err_failed", message, re.IGNORECASE):
            return False
        return any(e.kind == "policy_block" for e in self.events[-12:])

    def _on_pageerror(self, page: Any, error: Any) -> None:
        try:
            message = str(getattr(error, "message", "") or error)
            stack = str(getattr(error, "stack", "") or "")
            sources = re.findall(r"(https?://[^\s)]+?):\d+:\d+", stack)
            self._record(
                "page_error", f"{getattr(error, 'name', '') or 'Error'}: {message}", url=sources[0] if sources else "",
                page_url=page.url, first_party=self.is_first_party(sources[0]) if sources else True, policy_related=self._caused_by_policy(message),
            )
        except Exception:
            pass

    def _on_dialog(self, page: Any, dialog: Any) -> None:
        """Native dialogs block the page. Record and dismiss them; dismissing never confirms anything.

        Only an action that the tester asked for by name may be confirmed.
        """
        try:
            self._record("js_dialog", f"{dialog.type}: {dialog.message}", page_url=page.url)
        except Exception:
            pass
        try:
            dialog.accept() if self._grant and self._grant["purposes"] in ((SIGN_OUT,), (DELETION,)) else dialog.dismiss()
        except Exception:
            pass


def authorized(page: Any, *purposes: str) -> ContextManager[None]:
    """Permission of the guard on a page for something the tester asked for; nothing to do if the page has no guard."""
    guard = WorkflowNetworkInterceptor.attached_to(page)
    return guard.authorize_submissions(*purposes) if guard is not None else nullcontext()
