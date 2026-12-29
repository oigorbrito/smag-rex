"""SMAG MCP protocol handler, ported from smag-governance/src/openhands-mcp-protocol.mjs.

Port boundary: the capability dispatcher and the tool list belong to openhands-mcp-contract.mjs, which is not ported
yet. The handler takes the dispatcher and the tool list as inputs; the tests take the list from the recorded
contract (tests/fixtures/openhands_modules_parity.json, protocolMeta.tools).

Also ported here: toMcpCallToolResult from the contract, because the handler depends on it for every tool result.
"""

from __future__ import annotations

import json
from typing import Any, Optional

SMAG_MCP_PROTOCOL_VERSION = "2025-06-18"


def to_mcp_call_tool_result(result: Any) -> dict:
    # Mirrors JS `result && typeof result === "object"`: null, scalars and empty strings are wrapped.
    normalized = result if result is not None and isinstance(result, (dict, list)) else {"ok": True, "value": result}
    return {
        "content": [{"type": "text", "text": json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))}],
        "isError": isinstance(normalized, dict) and normalized.get("ok") is False,
    }


class SmagMcpProtocolHandler:
    def __init__(self, *, dispatcher: Any, tools: list) -> None:
        self._dispatcher = dispatcher
        self._tools = tools
        self._phase = "NEW"

    async def handle(self, message: Any) -> Optional[dict]:
        _validate_request(message)
        msg_id = message.get("id")
        method = message.get("method")
        params = message.get("params")

        if method == "initialize":
            if not isinstance(_get(params, "protocolVersion"), str) or not _get(params, "protocolVersion"):
                return _error(msg_id, -32602, "initialize requires protocolVersion")
            if not _is_object(_get(params, "clientInfo")):
                return _error(msg_id, -32602, "initialize requires clientInfo")
            if not _is_object(_get(params, "capabilities")):
                return _error(msg_id, -32602, "initialize requires capabilities")
            self._phase = "INITIALIZED"
            return _result(msg_id, {
                "protocolVersion": SMAG_MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "smag-governance", "version": "b1-contract"},
            })

        if method == "notifications/initialized":
            if self._phase != "INITIALIZED":
                return _error(msg_id, -32002, "initialize must complete before notifications/initialized")
            self._phase = "READY"
            return None

        if self._phase != "READY":
            return _error(msg_id, -32002, "SMAG MCP client must complete initialize + notifications/initialized")

        if method == "tools/list":
            return _result(msg_id, {"tools": self._tools})

        if method == "tools/call":
            name = _get(params, "name")
            args = _get(params, "arguments")
            if args is None:
                args = {}
            try:
                capability = await self._dispatcher.dispatch(name, args)
                return _result(msg_id, to_mcp_call_tool_result(capability))
            except Exception as cause:  # reported to the client as a tool error, as in the source
                return _result(msg_id, to_mcp_call_tool_result({"ok": False, "error": str(cause)}))

        return _error(msg_id, -32601, "Method not found: " + str(method))

    def snapshot_trajectory(self) -> Any:
        return self._dispatcher.snapshot_trajectory()


def _is_object(value: Any) -> bool:
    return isinstance(value, (dict, list)) and value is not None


def _get(params: Any, key: str) -> Any:
    return params.get(key) if isinstance(params, dict) else None


def _validate_request(message: Any) -> None:
    if not isinstance(message, dict):
        raise TypeError("MCP request must be an object")
    if message.get("jsonrpc") != "2.0":
        raise ValueError("MCP request jsonrpc must be 2.0")
    method = message.get("method")
    if not isinstance(method, str) or not method:
        raise TypeError("MCP request method must be a non-empty string")


def _result(msg_id: Any, value: Any) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id if msg_id is not None else None, "result": value}


def _error(msg_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id if msg_id is not None else None, "error": {"code": code, "message": message}}
