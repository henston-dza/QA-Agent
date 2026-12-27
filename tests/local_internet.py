"""A small internet for tests: servers on this computer play public and internal addresses.

What HINSHO would send to such an address can be watched this way, and nothing leaves the computer. It takes effect
where Python looks up a name and opens a connection, below every check of HINSHO, so none of them is replaced.
"""
from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from controlled_sites import Manifest, Request, Response, RunningSite, Site

PUBLIC, PARTNER = "93.184.216.34", "93.184.216.35"
METADATA, INTERNAL, THIS_COMPUTER = "169.254.169.254", "10.0.0.5", "127.0.0.1"

Route = Response | Callable[[Request], Response]


class LocalInternet:
    """Use as a context manager. Names and addresses that no test declared do not exist."""

    def __init__(self, monkeypatch) -> None:
        self.names: dict[str, list[list[str]]] = {}  # successive answers of the name service; the last one stays
        self.connections: list[str] = []
        self._servers: dict[str, RunningSite] = {}
        monkeypatch.setattr(socket, "getaddrinfo", self._getaddrinfo)
        monkeypatch.setattr(socket, "create_connection", self._create_connection)

    def serve(self, address: str, *names: str, routes: dict[str, Route] | None = None) -> list[Request]:
        """Let a server play an address on every port. Returns the list of the requests that arrive there."""
        received: list[Request] = []

        def handler(request: Request, state: dict[str, Any]) -> Response:
            received.append(request)
            route = (routes or {}).get(request.path) or (routes or {}).get("*") or Response("not here", 404)
            return route(request) if callable(route) else route

        self._servers[address] = RunningSite(Site(address, handler, Manifest("plays an address")))
        self.names.update({name: [[address]] for name in names})
        return received

    def _addresses(self, host: str) -> list[str]:
        answers = self.names.get(host.lower().rstrip("."))
        if answers:
            return answers.pop(0) if len(answers) > 1 else answers[0]
        if host.lower() == "localhost":
            return [THIS_COMPUTER]
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            try:
                address = ipaddress.ip_address(socket.inet_aton(host))
            except OSError:
                raise socket.gaierror(socket.EAI_NONAME, "getaddrinfo failed") from None
        return [str(getattr(address, "ipv4_mapped", None) or address)]

    def _getaddrinfo(self, host: str, port: Any, *args: Any, **kwargs: Any) -> list[tuple]:
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0)) for ip in self._addresses(host)]

    def _create_connection(self, address: tuple[str, int], *args: Any, **kwargs: Any) -> socket.socket:
        ip = self._addresses(address[0])[0]
        self.connections.append(ip)
        if ip not in self._servers:
            raise ConnectionRefusedError(f"no test server plays {ip}")
        sock = socket.socket()
        sock.settimeout(10)
        sock.connect((THIS_COMPUTER, urlsplit(self._servers[ip].url).port))
        return sock

    def __enter__(self) -> "LocalInternet":
        return self

    def __exit__(self, *exc: Any) -> None:
        for server in self._servers.values():
            server.close()
