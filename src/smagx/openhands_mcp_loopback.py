"""SMAG MCP loopback server: the HTTP endpoint the OpenHands agent calls.

Ported from smag-governance/src/openhands-mcp-loopback.mjs.

The endpoint binds 127.0.0.1 on an ephemeral port and requires a Bearer token (compared in constant time). It accepts
only POST /mcp with application/json and an Accept header that lists both JSON and event-stream, and it requires the
negotiated protocol version on every request after initialize. Error bodies and status codes match the source.

Concurrency: requests are handled on threads and processed one at a time (a lock), so the trajectory guard and the
diagnostics counters see a single order of calls.

Limits (stated in ADR-0014): chunked request bodies are refused with ``request-body-read-failed`` (the source reads
them). Keep-alive and socket-level timeouts are not reproduced beyond the standard library defaults.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional

from .openhands_mcp import SMAG_MCP_PROTOCOL_VERSION, SmagMcpProtocolHandler
from .openhands_mcp_contract import SMAG_OPENHANDS_MCP_TOOLS, OpenHandsMcpDispatcher

DEFAULT_MAX_BODY_BYTES = 64 * 1024
LOOPBACK_HOST = "127.0.0.1"
_TOKEN_MIN_LENGTH = 16


class LoopbackServer:
    def __init__(self, *, handler: Any, max_body_bytes: int, token: str) -> None:
        self._handler = handler
        self._max_body = max_body_bytes
        self._token = token
        self._closed = False
        self._lock = threading.Lock()
        self._request_count = 0
        self._initialize_count = 0
        self._tools_list_count = 0
        self._tool_call_count = 0
        self._tool_calls: list = []
        self._httpd = ThreadingHTTPServer((LOOPBACK_HOST, 0), self._make_request_handler())
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()
        self.url = "http://" + LOOPBACK_HOST + ":" + str(self._httpd.server_address[1]) + "/mcp"
        self.protocol_version = SMAG_MCP_PROTOCOL_VERSION
        self.transport = "streamable-http"

    # ---- public API ------------------------------------------------------------------------------

    def get_client_config(self) -> dict:
        if self._closed:
            raise RuntimeError("SMAG MCP loopback server is closed")
        return {
            "url": self.url,
            "transport": "streamable-http",
            "headers": {"Authorization": "Bearer " + self._token},
        }

    def snapshot_trajectory(self) -> Any:
        return self._handler.snapshot_trajectory()

    def snapshot_diagnostics(self) -> dict:
        with self._lock:
            return {
                "requestCount": self._request_count,
                "initializeCount": self._initialize_count,
                "toolsListCount": self._tools_list_count,
                "toolCallCount": self._tool_call_count,
                "toolCalls": [dict(call) for call in self._tool_calls],
            }

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2)

    # ---- request processing ----------------------------------------------------------------------

    def _make_request_handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:  # keep test output quiet
                pass

            def _respond(self, status: int, payload: Any, extra: Optional[dict] = None) -> None:
                body = b"" if payload is None else json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                if payload is not None:
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Cache-Control", "no-store")
                for name, value in (extra or {}).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _handle(self, method: str) -> None:
                length_text = self.headers.get("Content-Length")
                transfer = (self.headers.get("Transfer-Encoding") or "").lower()
                raw, too_large = server._read_body(self, length_text, transfer)
                status, payload, extra = server._dispatch(
                    method=method,
                    path=self.path,
                    headers=self.headers,
                    raw=raw,
                    too_large=too_large,
                    chunked=("chunked" in transfer),
                )
                self._respond(status, payload, extra)

            def do_GET(self) -> None:
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

            def do_PUT(self) -> None:
                self._handle("PUT")

            def do_DELETE(self) -> None:
                self._handle("DELETE")

            def do_PATCH(self) -> None:
                self._handle("PATCH")

            def do_OPTIONS(self) -> None:
                self._handle("OPTIONS")

        return Handler

    def _read_body(self, handler: BaseHTTPRequestHandler, length_text: Optional[str], transfer: str) -> tuple:
        """Read up to max+1 bytes and drain the rest, so a refused request still leaves the socket clean."""
        if "chunked" in transfer:
            return b"", False
        try:
            length = int(length_text) if length_text is not None else 0
        except ValueError:
            length = 0
        remaining = max(0, length)
        keep = bytearray()
        too_large = False
        while remaining > 0:
            chunk = handler.rfile.read(min(65536, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            if len(keep) <= self._max_body:
                keep.extend(chunk)
            if len(keep) > self._max_body:
                too_large = True
        return bytes(keep), too_large

    def _dispatch(self, *, method: str, path: str, headers: Any, raw: bytes, too_large: bool, chunked: bool) -> tuple:
        if self._closed:
            return 503, {"error": "server-closed"}, None

        auth = headers.get("Authorization")
        if not _is_authorized(auth, self._token):
            return 401, {"error": "unauthorized"}, {"WWW-Authenticate": 'Bearer realm="smag-mcp"'}

        if not _valid_host_header(headers.get("Host")):
            return 403, {"error": "invalid-host"}, None

        if path != "/mcp":
            return 404, {"error": "not-found"}, None

        if method == "GET":
            return 405, {"error": "sse-not-supported"}, {"Allow": "POST"}
        if method != "POST":
            return 405, {"error": "method-not-allowed"}, {"Allow": "POST"}

        content_type = str(headers.get("Content-Type") or "").lower()
        if not content_type.startswith("application/json"):
            return 415, {"error": "content-type-must-be-application-json"}, None

        accept = str(headers.get("Accept") or "").lower()
        if "application/json" not in accept or "text/event-stream" not in accept:
            return 406, {"error": "accept-must-include-application-json-and-text-event-stream"}, None

        if chunked:
            return 400, {"error": "request-body-read-failed"}, None
        if too_large:
            return 413, {"error": "request-body-too-large"}, None
        if not raw:
            return 400, {"error": "request-body-required"}, None
        try:
            value = json.loads(raw.decode("utf-8"))
        except ValueError:
            return 400, {"error": "invalid-json"}, None

        with self._lock:
            return self._process(value, headers)

    def _process(self, value: Any, headers: Any) -> tuple:
        self._request_count += 1
        method = value.get("method") if isinstance(value, dict) else None
        if method == "initialize":
            self._initialize_count += 1
        if method == "tools/list":
            self._tools_list_count += 1
        if method == "tools/call":
            self._tool_call_count += 1

        if method != "initialize":
            version = headers.get("MCP-Protocol-Version")
            if version != SMAG_MCP_PROTOCOL_VERSION:
                return 400, {"error": "invalid-mcp-protocol-version", "expected": SMAG_MCP_PROTOCOL_VERSION}, None

        try:
            response = _run(self._handler.handle(value))
        except Exception as error:  # noqa: BLE001 - mirrors the source catch-all
            return 500, {"error": "internal-error", "reason": str(error)}, None

        if method == "tools/call":
            params = value.get("params") if isinstance(value, dict) else None
            name = params.get("name") if isinstance(params, dict) else None
            is_error = bool(_truthy_field(response, "error") or _truthy_field(_truthy_field(response, "result"), "isError"))
            self._tool_calls.append({
                "name": name if isinstance(name, str) else None,
                "ok": not is_error,
                "isError": is_error,
            })

        if response is None:
            return 202, None, None
        return 200, response, {"MCP-Protocol-Version": SMAG_MCP_PROTOCOL_VERSION}


def _run(awaitable: Any) -> Any:
    return asyncio.run(awaitable)


def _truthy_field(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, dict) else None


def _is_authorized(header: Any, token: str) -> bool:
    if not isinstance(header, str) or not header.startswith("Bearer "):
        return False
    candidate = header[len("Bearer "):].encode("utf-8")
    expected = token.encode("utf-8")
    return len(candidate) == len(expected) and hmac.compare_digest(candidate, expected)


def _valid_host_header(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    host = value.lower()
    return host == LOOPBACK_HOST or host.startswith(LOOPBACK_HOST + ":") or host == "localhost" or host.startswith("localhost:")


def create_smag_mcp_loopback_server(
    *,
    boundary: Any = None,
    handler: Any = None,
    dispatcher: Any = None,
    max_mutations: int = 24,
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    token: Optional[str] = None,
) -> LoopbackServer:
    if isinstance(max_body_bytes, bool) or not isinstance(max_body_bytes, int) or max_body_bytes <= 0:
        raise TypeError("SMAG MCP maxBodyBytes must be a positive integer")
    token = token if token is not None else secrets.token_urlsafe(32)
    if not isinstance(token, str) or len(token) < _TOKEN_MIN_LENGTH:
        raise TypeError("SMAG MCP loopback token must be at least 16 characters")
    if handler is None:
        active_dispatcher = dispatcher if dispatcher is not None else OpenHandsMcpDispatcher(boundary=boundary, max_mutations=max_mutations)
        handler = SmagMcpProtocolHandler(dispatcher=active_dispatcher, tools=SMAG_OPENHANDS_MCP_TOOLS)
    return LoopbackServer(handler=handler, max_body_bytes=max_body_bytes, token=token)
