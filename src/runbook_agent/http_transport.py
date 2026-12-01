"""HTTP transport for the MCP server (JSON-only "streamable HTTP": POST /mcp).

Each POST carries one JSON-RPC message and gets one JSON reply. There is no
streaming and no server-initiated messages. The server binds to loopback by
default, rejects requests whose ``Origin`` is not local (DNS-rebinding guard),
and can require a bearer token.
"""

from __future__ import annotations

import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .server import RunbookServer

ENDPOINT = "/mcp"
MAX_BODY = 1_000_000
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


def make_http_server(server: RunbookServer, host: str = "127.0.0.1", port: int = 8765,
                     token: str | None = None) -> ThreadingHTTPServer:
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        server_version = "runbook-agent"

        def log_message(self, *_):  # keep stderr quiet
            pass

        def _send(self, status: int, body: dict | None = None, headers: dict | None = None):
            data = json.dumps(body).encode() if body is not None else b""
            self.send_response(status)
            if body is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _error(self, status: int, code: int, message: str, headers: dict | None = None):
            self._send(status, {"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": message}}, headers)

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            if not origin:
                return True
            return (urlsplit(origin).hostname or "") in LOCAL_HOSTS

        def _authorized(self) -> bool:
            if token is None:
                return True
            supplied = self.headers.get("Authorization", "")
            return hmac.compare_digest(supplied.encode(), f"Bearer {token}".encode())

        def do_POST(self):
            if urlsplit(self.path).path != ENDPOINT:
                return self._error(404, -32600, f"not found: use POST {ENDPOINT}")
            if not self._origin_ok():
                return self._error(403, -32600, "origin not allowed")
            if not self._authorized():
                return self._error(401, -32600, "missing or wrong bearer token",
                                   {"WWW-Authenticate": "Bearer"})
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self._error(411, -32600, "Content-Length required")
            if length < 0 or length > MAX_BODY:
                return self._error(413, -32600, "request body too large")
            raw = self.rfile.read(length)
            try:
                msg = json.loads(raw)
            except ValueError:
                return self._error(400, -32700, "parse error")
            if not isinstance(msg, dict):
                return self._error(400, -32600, "expected a single JSON-RPC object")
            with lock:  # one command at a time, like the stdio server
                reply = server.handle(msg)
            if reply is None:
                return self._send(202)
            self._send(200, reply)

        def do_GET(self):
            self._error(405, -32600, f"only POST {ENDPOINT} is supported", {"Allow": "POST"})

        do_DELETE = do_PUT = do_GET

    return ThreadingHTTPServer((host, port), Handler)

