"""Tiny JSON-over-HTTP server for this computer only.

Binds to 127.0.0.1. Every request needs an allowed Host and the X-Dashboard
header, so another website open in the browser cannot call it: the custom
header forces a CORS preflight, which is never answered.
"""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Mapping
from urllib.parse import parse_qsl, urlsplit

UI_PORT = 5173
MAX_BODY = 64 * 1024
Route = Callable[[Mapping[str, str], dict], dict]


class ApiError(Exception):
    def __init__(self, status: int, code: str):
        self.status, self.code = status, code
        super().__init__(code)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, address reuse would let a second program share the port.
    allow_reuse_address = os.name != "nt"


def make_server(port: int, routes: Mapping[tuple[str, str], Route]) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        timeout = 15

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def _handle(self, method: str) -> None:
            try:
                status, out = 200, self._dispatch(method)
            except ApiError as exc:
                status, out = exc.status, {"error": exc.code}
            except Exception as exc:  # type name only: messages could hold data
                status, out = 500, {"error": f"INTERNAL_{type(exc).__name__}"}
            data = json.dumps(out, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _dispatch(self, method: str) -> dict:
            raw = self._read_body() if method == "POST" else b""
            own = self.server.server_address[1]
            hosts = {f"{h}:{p}" for h in ("127.0.0.1", "localhost") for p in (own, UI_PORT)}
            if self.headers.get("Host") not in hosts:
                raise ApiError(403, "HOST_NOT_ALLOWED")
            origin = self.headers.get("Origin")
            if origin is not None and origin not in {f"http://{h}" for h in hosts}:
                raise ApiError(403, "ORIGIN_NOT_ALLOWED")
            if self.headers.get("X-Dashboard") != "1":
                raise ApiError(403, "DASHBOARD_HEADER_MISSING")
            url = urlsplit(self.path)
            route = routes.get((method, url.path))
            if route is None:
                raise ApiError(404, "NOT_FOUND")
            body: dict = {}
            if method == "POST":
                try:
                    body = json.loads(raw)
                except ValueError:
                    raise ApiError(400, "BODY_NOT_JSON") from None
                if not isinstance(body, dict):
                    raise ApiError(400, "BODY_NOT_AN_OBJECT")
            return route(dict(parse_qsl(url.query)), body)

        def _read_body(self) -> bytes:
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                raise ApiError(411, "LENGTH_REQUIRED") from None
            if not 0 <= length <= MAX_BODY:
                raise ApiError(413, "BODY_TOO_LARGE")
            return self.rfile.read(length)

        def log_message(self, *args) -> None:  # keep requests out of the terminal
            pass

    return _Server(("127.0.0.1", port), Handler)
