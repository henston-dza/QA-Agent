"""What protects the HTTP interface besides the access key.

Without a key only the network keeps strangers away, and a browser on that network can be used against the server: any
website that is open in it may send requests, and may even read the answers after it has pointed its own name at the
address of this server (DNS rebinding). So a server without a key only answers under names of local networks, and only
accepts changes that come from its own pages. With a key neither is needed, because no other website knows it.
"""
from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

# A request describes a test. The server reads the whole body before it can check anything in it.
MAX_BODY_BYTES = 5_000_000
# Names that cannot be registered on the public internet.
_LOCAL_SUFFIXES = (".localhost", ".localdomain", ".local", ".lan", ".home", ".internal", ".intranet", ".home.arpa", ".test")
_READING = frozenset({"GET", "HEAD", "OPTIONS"})
_DOCUMENTATION = ("/docs", "/redoc")

_COMMON = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "SAMEORIGIN", "Referrer-Policy": "no-referrer", "Cross-Origin-Resource-Policy": "same-origin"}
_INTERFACE_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' data: https://fonts.gstatic.com; "
    "img-src 'self' data: blob:; media-src 'self' blob:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
)
# Reports and evidence show what a tested website contains. Nothing in them is ever carried out.
_REPORT_POLICY = "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' data: blob:; font-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
_ACTIVE_CONTENT = ("text/html", "application/xhtml+xml", "image/svg+xml", "application/xml", "text/xml")


def trusted_origins() -> list[str]:
    """Pages of other servers that may use this one, as the operator listed them."""
    return [entry.strip() for entry in os.environ.get("QA_CORS_ORIGINS", "http://localhost:8080").split(",") if entry.strip()]


def _host_name(address: str) -> str:
    try:
        return (urlsplit(address if "//" in address else f"//{address}").hostname or "").rstrip(".")
    except ValueError:
        return ""


def _is_local_name(name: str) -> bool:
    try:
        ipaddress.ip_address(name.partition("%")[0])
        return True  # an address cannot be pointed somewhere else
    except ValueError:
        return "." not in name or name.endswith(_LOCAL_SUFFIXES)


def refusal(method: str, path: str, headers: Mapping[str, str]) -> str:
    """Why a request to the API of a server without an access key is not served, or an empty text."""
    trusted = trusted_origins()
    if os.environ.get("QA_API_KEY") or "*" in trusted or not path.startswith("/api/"):
        return ""
    host, origin = headers.get("host", ""), headers.get("origin", "")
    name = _host_name(host)
    if not _is_local_name(name) and name not in {_host_name(entry) for entry in trusted}:
        return f"This server has no access key, so it does not answer under the name '{name[:100]}'. Set QA_API_KEY, or list the address in QA_CORS_ORIGINS if the server is meant to be used under it."
    if method.upper() not in _READING and origin and origin not in trusted and urlsplit(origin).netloc.lower() != host.lower():
        return "This request was sent by the page of another website. Set QA_API_KEY, or list that website in QA_CORS_ORIGINS if it is meant to use this server."
    return ""


def protective_headers(path: str, content_type: str = "") -> dict[str, str]:
    """Headers that tell a browser what it may do with an answer of this server."""
    headers, kind = dict(_COMMON), content_type.partition(";")[0].strip().lower()
    if path.startswith("/api/"):
        headers["Cache-Control"] = "no-store"  # results belong to those who have the key, not to a cache on their computer
        if kind in _ACTIVE_CONTENT:
            headers["Content-Security-Policy"] = f"{_REPORT_POLICY}; sandbox" if path.startswith("/api/artifacts/") else _REPORT_POLICY
    elif kind == "text/html" and not path.startswith(_DOCUMENTATION):
        headers["Content-Security-Policy"] = _INTERFACE_POLICY
    return headers


class Protection:
    """ASGI middleware that applies the rules above to every request, also to those that another part answers."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        from starlette.datastructures import Headers, MutableHeaders
        from starlette.exceptions import HTTPException
        from starlette.responses import JSONResponse

        path, headers, received = scope["path"], Headers(scope=scope), 0

        async def protected_send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                answer = MutableHeaders(scope=message)
                for name, value in protective_headers(path, answer.get("content-type", "")).items():
                    answer.setdefault(name, value)
            await send(message)

        async def limited_receive() -> dict[str, Any]:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > MAX_BODY_BYTES:
                raise HTTPException(status_code=413, detail="The request is too large.")
            return message

        reason, length = refusal(scope["method"], path, headers), headers.get("content-length", "")
        if reason:
            await JSONResponse({"detail": reason}, status_code=403)(scope, receive, protected_send)
        elif length.isdigit() and int(length) > MAX_BODY_BYTES:
            await JSONResponse({"detail": "The request is too large."}, status_code=413)(scope, receive, protected_send)
        else:
            await self.app(scope, limited_receive, protected_send)
