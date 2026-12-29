"""In-process SMAG MCP fixture server (no HTTP), ported from openhands-mcp-fixture-server.mjs.

It is the same JSON-RPC surface as the loopback for tests that do not need HTTP. Its validation messages and its
handling of dispatcher errors (mapped to tool results with isError) are the source's, and they differ slightly from the
protocol handler's: the fixture says ``must equal 2.0``; the protocol handler says ``must be 2.0``.
"""

from __future__ import annotations

from typing import Any, Optional

from .openhands_mcp import to_mcp_call_tool_result
from .openhands_mcp_contract import SMAG_OPENHANDS_MCP_TOOLS, OpenHandsMcpDispatcher


class FixtureAbortError(Exception):
    name = "AbortError"


class OpenHandsMcpFixtureServer:
    def __init__(self, *, boundary: Any = None, dispatcher: Any = None) -> None:
        self._dispatcher = dispatcher if dispatcher is not None else OpenHandsMcpDispatcher(boundary=boundary)

    async def request(self, message: Any, *, signal: Optional[Any] = None) -> dict:
        _validate_json_rpc_request(message)
        if signal is not None and signal.aborted:
            raise FixtureAbortError("MCP request aborted")
        method = message.get("method")
        msg_id = message.get("id")

        if method == "initialize":
            return _response(msg_id, {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "smag-openhands-mcp-fixture", "version": "0.1.0"},
            })
        if method == "tools/list":
            return _response(msg_id, {"tools": SMAG_OPENHANDS_MCP_TOOLS})
        if method == "tools/call":
            params = message.get("params")
            name = params.get("name") if isinstance(params, dict) else None
            arguments = params.get("arguments") if isinstance(params, dict) else None
            if arguments is None:
                arguments = {}
            if not isinstance(name, str) or not name:
                return _error_response(msg_id, -32602, "tools/call requires params.name")
            try:
                if signal is not None and signal.aborted:
                    raise FixtureAbortError("MCP request aborted")
                result = await self._dispatcher.dispatch(name, arguments)
                return _response(msg_id, to_mcp_call_tool_result(result))
            except FixtureAbortError:
                raise
            except Exception as error:  # noqa: BLE001 - mapped to a tool error, as in the source
                return _response(msg_id, to_mcp_call_tool_result({"ok": False, "error": str(error)}))
        return _error_response(msg_id, -32601, "method not found: " + str(method))


def _validate_json_rpc_request(message: Any) -> None:
    if not isinstance(message, dict):
        raise TypeError("MCP request must be an object")
    if message.get("jsonrpc") != "2.0":
        raise ValueError("MCP request jsonrpc must equal 2.0")
    method = message.get("method")
    if not isinstance(method, str) or not method:
        raise ValueError("MCP request method is required")


def _response(msg_id: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error_response(msg_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}
