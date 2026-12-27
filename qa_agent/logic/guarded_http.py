"""Requests that HINSHO sends itself, without a browser, limited to addresses the network rule permits.

``urllib.request.urlopen`` also reads files, follows every redirect together with all headers, and connects to
whatever a name resolves to at that moment. :func:`guarded_urlopen` can replace it wherever an address comes from a
test request, a website or an API description:

* only http and https;
* every redirect is judged like a first address, and loses all credentials when it leaves the origin;
* a connection is only opened to an address that was judged immediately before, so a name that suddenly
  resolves to an internal address leads nowhere.

The rule itself is in :mod:`qa_agent.logic.safety`. A proxy that the operator configured is used as before; it
resolves names on its own, so only the check in advance applies then.
"""
from __future__ import annotations

import http.client
import socket
import string
import time
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import AbstractHTTPHandler, OpenerDirector, ProxyHandler, Request, UnknownHandler
from urllib.response import addinfourl

from qa_agent.logic.safety import SafetyError, leads_to_this_computer, permitted_addresses, resolve_url, same_origin, validate_network_target_safety

MAX_REDIRECTS = 10
MAX_BYTES = 5_000_000
_REDIRECTS = (301, 302, 303, 307, 308)
_HARMLESS_HEADERS = ("accept", "user-agent")


class RefusedAddress(URLError):
    """The network rule forbids an address. The text names its host at most, never the path or a password."""


class _GuardedHandler(AbstractHTTPHandler):
    http_request = https_request = AbstractHTTPHandler.do_request_

    def __init__(self, allow_loopback: bool) -> None:
        super().__init__()
        self.allow_loopback = allow_loopback

    def http_open(self, request: Request):
        return self._open(http.client.HTTPConnection, request)

    def https_open(self, request: Request):
        return self._open(http.client.HTTPSConnection, request)

    def _open(self, kind: type[http.client.HTTPConnection], request: Request):
        def connection(host: str, **options) -> http.client.HTTPConnection:
            made = kind(host, **options)
            if request.host == urlsplit(request.full_url).netloc:  # otherwise this is the way to the proxy
                made._create_connection = self._connect
            return made
        return self.do_open(connection, request)

    def _connect(self, address: tuple[str, int], timeout: float, source_address=None) -> socket.socket:
        host, port = address
        problem: OSError = socket.gaierror(socket.EAI_NONAME, "The name has no address")
        for ip in permitted_addresses(host, port, self.allow_loopback):
            try:
                return socket.create_connection((ip, port), timeout, source_address)
            except OSError as exc:
                problem = exc
        raise problem


def _require_permitted(url: str, allow_loopback: bool) -> None:
    permitted, reason = validate_network_target_safety(url, allow_loopback)
    if permitted and "@" in urlsplit(url).netloc:
        permitted, reason = False, "an address with a user name or password in it is not requested"
    if not permitted:
        raise RefusedAddress(reason)


def _read(response: http.client.HTTPResponse, seconds: float) -> bytes:
    body, end = bytearray(), time.monotonic() + seconds
    while chunk := response.read1(65_536):
        body += chunk
        if len(body) > MAX_BYTES:
            raise URLError(f"the answer is larger than {MAX_BYTES // 1_000_000} MB")
        if time.monotonic() > end:
            raise URLError(TimeoutError(f"the answer took longer than {seconds:g} seconds"))
    return bytes(body)


def _next_request(request: Request, status: int, location: str) -> Request | None:
    """The request a redirect asks for, or None if following it would repeat an action somewhere else."""
    method = request.get_method()
    if method not in ("GET", "HEAD") and not (method == "POST" and status in (301, 302, 303)):
        return None
    target = quote(resolve_url(request.full_url, location), encoding="iso-8859-1", safe=string.punctuation)
    same = same_origin(target, request.full_url)
    headers = {name: value for name, value in request.headers.items()
               if name.lower() in _HARMLESS_HEADERS or (same and name.lower() not in ("content-length", "content-type"))}
    return Request(target, headers=headers, method="HEAD" if method == "HEAD" else "GET")


def guarded_urlopen(request: Request | str, timeout: float = 10, *, allow_loopback: bool | None = None, same_origin_only: bool = False) -> addinfourl:
    """Like ``urllib.request.urlopen``, for permitted addresses only. The answer is read completely and closed.

    ``allow_loopback`` says whether the computer that runs HINSHO may be reached. Without it, the tester is taken
    to have chosen the address, and redirects may only lead there if the address did so itself. Pass it for addresses
    that a website or an API description supplied. With ``same_origin_only`` a redirect to another origin is not
    followed but raised as the ``HTTPError`` that it is.
    """
    url = request.full_url if isinstance(request, Request) else str(request)
    if allow_loopback is None:
        allow_loopback = leads_to_this_computer(url)
    _require_permitted(url, allow_loopback)
    request = request if isinstance(request, Request) else Request(url)
    opener = OpenerDirector()
    for handler in (ProxyHandler(), UnknownHandler(), _GuardedHandler(allow_loopback)):
        opener.add_handler(handler)

    for _ in range(MAX_REDIRECTS + 1):
        try:
            with opener.open(request, timeout=timeout) as response:
                status, reason, headers, body = response.status, response.reason, response.headers, _read(response, timeout)
        except SafetyError as exc:
            raise RefusedAddress(str(exc)) from None
        except (http.client.HTTPException, UnicodeError) as exc:
            raise URLError(f"no valid HTTP exchange ({type(exc).__name__})") from exc
        if 200 <= status < 300:
            return addinfourl(BytesIO(body), headers, request.full_url, status)
        location = headers.get("Location")
        follow = _next_request(request, status, location) if status in _REDIRECTS and location else None
        if follow is None or (same_origin_only and not same_origin(follow.full_url, request.full_url)):
            raise HTTPError(request.full_url, status, reason, headers, BytesIO(body))
        _require_permitted(follow.full_url, allow_loopback)
        request = follow
    raise URLError(f"more than {MAX_REDIRECTS} redirects")
