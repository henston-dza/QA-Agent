"""A small website whose pages and WebSockets share one address. It writes down everything that arrives."""
from __future__ import annotations

import base64
import hashlib
import struct
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

HTML = "text/html; charset=utf-8"


class WebSocketSite:
    """``pages`` maps a path to a text, or to ``(content type, text, headers)``. Every message is answered with "ok"."""

    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages, self.requests, self.sockets, self.messages = pages, [], [], []
        site = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def answer(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.headers.get("Upgrade", "").lower() == "websocket":
                    self.close_connection = True
                    site.sockets.append(self.path)
                    site._talk(self)
                    return
                site.requests.append((self.command, self.path))
                page = site.pages.get(self.path.split("?")[0], ("text/plain", "", {}))
                kind, text, headers = page if isinstance(page, tuple) else (HTML, page, {})
                self.send_response(200)
                for name, value in {"Content-Type": kind, "Content-Length": str(len(text.encode())), **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(text.encode())

            do_GET = do_POST = do_DELETE = answer

            def log_message(self, *_: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._server.handle_error = lambda *_: None  # a browser that closes hangs up in the middle of things
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/"

    def _talk(self, connection: BaseHTTPRequestHandler) -> None:
        accepted = base64.b64encode(hashlib.sha1(connection.headers["Sec-WebSocket-Key"].encode() + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()).decode()
        connection.wfile.write(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accepted}\r\n\r\n".encode())
        read: Callable[[int], bytes] = connection.rfile.read
        while len(head := read(2)) == 2:
            size = head[1] & 127
            if size > 125:
                size = struct.unpack(">H" if size == 126 else ">Q", read(2 if size == 126 else 8))[0]
            mask, data = read(4), read(size)
            data = bytes(byte ^ mask[n % 4] for n, byte in enumerate(data))
            if head[0] & 15 == 8:
                return
            self.messages.append(data.decode() if head[0] & 15 == 1 else data)
            connection.wfile.write(b"\x81\x02ok")

    def __enter__(self) -> WebSocketSite:
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
