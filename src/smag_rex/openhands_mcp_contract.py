"""SMAG MCP capability dispatcher and harness trajectory guard.

Ported from smag-governance/src/openhands-mcp-contract.mjs and the guard in executor-harness.mjs
(createHarnessTrajectoryGuard, classifyAction). The repository-map builder in executor-harness.mjs is not ported.

Port notes:
- The tool definitions are exported from the JavaScript contract to data/openhands_mcp_tools.json and compared in the
  tests, so they are not retyped by hand.
- The capability boundary (listFiles, readFile, search, writeFile, replaceText) is an input. This module does not
  implement file access; it checks arguments, enforces the observation-before-mutation rules and the mutation limit,
  and passes the boundary's results through the same normalization as the source.
- Integers follow JavaScript Number.isInteger: an integral float such as 2.0 is an integer.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Optional

_DATA = Path(__file__).with_name("data") / "openhands_mcp_tools.json"
SMAG_OPENHANDS_MCP_TOOLS: list = json.loads(_DATA.read_text(encoding="utf-8"))
_TOOL_NAMES = {tool["name"] for tool in SMAG_OPENHANDS_MCP_TOOLS}

_ALLOWED_KEYS = {
    "smag_list": {"path", "depth"},
    "smag_read": {"path", "start_line", "end_line"},
    "smag_search": {"pattern", "path"},
    "smag_write": {"path", "content"},
    "smag_replace": {"path", "old_text", "new_text"},
    "smag_submit": {"summary"},
}


def classify_action(command: Any) -> str:
    name = re.split(r"\s+", str(command if command is not None else "").strip(), maxsplit=1)[0]
    if name in ("smag-list", "smag-read", "smag-search"):
        return "observation"
    if name in ("smag-write-b64", "smag-replace-b64"):
        return "mutation"
    if name == "smag-submit":
        return "terminal"
    return "other"


def to_trajectory_action(name: str) -> dict:
    return {
        "smag_list": {"command": "smag-list"},
        "smag_read": {"command": "smag-read"},
        "smag_search": {"command": "smag-search"},
        "smag_write": {"command": "smag-write-b64"},
        "smag_replace": {"command": "smag-replace-b64"},
        "smag_submit": {"command": "smag-submit"},
    }.get(name, {"command": "" if name is None else str(name)})


class HarnessTrajectoryGuard:
    def __init__(self, *, require_observation_before_mutation: bool = True, max_mutations: int = 24) -> None:
        self._require_observation = require_observation_before_mutation
        self._max_mutations = max_mutations
        self._observations = 0
        self._mutations = 0
        self._post_mutation_observations = 0
        self._events: list = []

    def before_action(self, action: dict) -> str:
        command = str((action or {}).get("command") or "").strip()
        kind = classify_action(command)
        if kind == "mutation":
            if self._require_observation and self._observations == 0:
                raise RuntimeError("harness guard: repository observation is required before mutation")
            if self._mutations >= self._max_mutations:
                raise RuntimeError("harness guard: mutation limit exceeded")
        if kind == "terminal" and self._mutations > 0 and self._post_mutation_observations == 0:
            raise RuntimeError("harness guard: post-mutation observation is required before submit")
        head = re.split(r"\s+", command, maxsplit=1)[0] if command else ""
        self._events.append({"kind": kind, "command": head})
        return kind

    def after_action(self, action: dict, result: Any) -> None:
        kind = classify_action(str((action or {}).get("command") or "").strip())
        ok = not (isinstance(result, dict) and result.get("ok") is False)
        if kind == "observation" and ok:
            self._observations += 1
            if self._mutations > 0:
                self._post_mutation_observations += 1
        if kind == "mutation" and ok:
            self._mutations += 1
            self._post_mutation_observations = 0

    def snapshot(self) -> dict:
        return {
            "observations": self._observations,
            "mutations": self._mutations,
            "postMutationObservations": self._post_mutation_observations,
            "events": [dict(e) for e in self._events],
        }


class OpenHandsMcpDispatcher:
    _MISSING = object()

    def __init__(self, *, boundary: Any = None, max_mutations: int = 24, guard: Optional[HarnessTrajectoryGuard] = None) -> None:
        if boundary is None:
            raise TypeError("OpenHands MCP dispatcher requires a SMAG capability boundary")
        self._boundary = boundary
        self.tools = SMAG_OPENHANDS_MCP_TOOLS
        self._guard = guard if guard is not None else HarnessTrajectoryGuard(max_mutations=max_mutations)

    async def dispatch(self, name: Any, args: Any = _MISSING) -> Any:
        if args is OpenHandsMcpDispatcher._MISSING:
            args = {}
        _assert_known_tool(name)
        _assert_plain_object(args)
        _validate_tool_arguments(name, args)

        action = to_trajectory_action(name)
        self._guard.before_action(action)

        if name == "smag_list":
            _require_method(self._boundary, "listFiles")
            result = _normalize(await _call(self._boundary, "listFiles", _or(args.get("path"), "."), _or(args.get("depth"), 3)))
        elif name == "smag_read":
            _require_method(self._boundary, "readFile")
            _require_string(args.get("path"), "path")
            result = _normalize(await _call(self._boundary, "readFile", args["path"], args.get("start_line"), args.get("end_line")))
        elif name == "smag_search":
            _require_method(self._boundary, "search")
            _require_string(args.get("pattern"), "pattern")
            result = _normalize(await _call(self._boundary, "search", args["pattern"], _or(args.get("path"), ".")))
        elif name == "smag_write":
            _require_method(self._boundary, "writeFile")
            _require_string(args.get("path"), "path")
            _require_string(args.get("content"), "content", allow_empty=True)
            result = _normalize(await _call(self._boundary, "writeFile", args["path"], args["content"]))
        elif name == "smag_replace":
            _require_method(self._boundary, "replaceText")
            _require_string(args.get("path"), "path")
            _require_string(args.get("old_text"), "old_text", allow_empty=True)
            _require_string(args.get("new_text"), "new_text", allow_empty=True)
            result = _normalize(await _call(self._boundary, "replaceText", args["path"], args["old_text"], args["new_text"]))
        else:  # smag_submit
            summary = args.get("summary")
            result = {"ok": True, "terminal": True, "summary": summary if isinstance(summary, str) else ""}

        self._guard.after_action(action, result)
        return result

    def snapshot_trajectory(self) -> dict:
        return self._guard.snapshot()


def _or(value: Any, default: Any) -> Any:
    return default if value is None else value


async def _call(boundary: Any, method: str, *args: Any) -> Any:
    # JS passes undefined for missing optional arguments; the boundary receives None for them.
    value = getattr(boundary, method)(*args)
    if hasattr(value, "__await__"):
        value = await value
    return value


def _require_method(boundary: Any, name: str) -> None:
    if not callable(getattr(boundary, name, None)):
        raise TypeError("SMAG capability boundary requires " + name)


def _require_string(value: Any, name: str, allow_empty: bool = False) -> None:
    if not isinstance(value, str) or (not allow_empty and not value):
        raise TypeError("SMAG MCP " + name + " must be " + ("a string" if allow_empty else "a non-empty string"))


def _require_integer_range(value: Any, name: str, minimum: Optional[int] = None, maximum: Optional[int] = None) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not _is_js_integer(value):
        raise TypeError("SMAG MCP " + name + " must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError("SMAG MCP " + name + " must be >= " + str(minimum))
    if maximum is not None and value > maximum:
        raise ValueError("SMAG MCP " + name + " must be <= " + str(maximum))


def _is_js_integer(value: Any) -> bool:
    return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value) and value.is_integer())


def _normalize(value: Any) -> Any:
    if value is not None and isinstance(value, (dict, list)):
        return value
    return {"ok": True, "value": value}


def _assert_known_tool(name: Any) -> None:
    if not isinstance(name, str) or name not in _TOOL_NAMES:
        raise ValueError("unknown SMAG MCP tool: " + str(name))


def _assert_plain_object(value: Any) -> None:
    if value is None or not isinstance(value, dict):
        raise TypeError("SMAG MCP arguments must be an object")
    if "workspaceRoot" in value or "cwd" in value:
        raise ValueError("SMAG MCP caller cannot choose workspace authority")


def _validate_tool_arguments(name: str, args: dict) -> None:
    allowed = _ALLOWED_KEYS[name]
    for key in args:
        if key not in allowed:
            raise ValueError("unknown argument for " + name + ": " + str(key))

    if name == "smag_list":
        if args.get("path") is not None:
            _require_string(args["path"], "path")
        if args.get("depth") is not None:
            _require_integer_range(args["depth"], "depth", 0, 8)
        return

    if name == "smag_read":
        _require_string(args.get("path"), "path")
        if args.get("start_line") is not None:
            _require_integer_range(args["start_line"], "start_line", 1)
        if args.get("end_line") is not None:
            _require_integer_range(args["end_line"], "end_line", 1)
        if args.get("start_line") is not None and args.get("end_line") is not None and args["end_line"] < args["start_line"]:
            raise ValueError("SMAG MCP end_line must be greater than or equal to start_line")
        return

    if name == "smag_search":
        _require_string(args.get("pattern"), "pattern")
        if args.get("path") is not None:
            _require_string(args["path"], "path")
        return

    if name == "smag_write":
        _require_string(args.get("path"), "path")
        _require_string(args.get("content"), "content", allow_empty=True)
        return

    if name == "smag_replace":
        _require_string(args.get("path"), "path")
        _require_string(args.get("old_text"), "old_text", allow_empty=True)
        _require_string(args.get("new_text"), "new_text", allow_empty=True)
        return

    if name == "smag_submit" and args.get("summary") is not None and not isinstance(args["summary"], str):
        raise TypeError("SMAG MCP summary must be a string")
