"""mini-SWE command broker: the only shell-like surface the mini-SWE agent gets.

Ported from smag-governance/src/mini-swe-command-broker.mjs.

The broker refuses compound shell syntax, allowlists plain commands, refuses arguments that escape the staging
workspace, and maps ``smag-*`` virtual commands onto the capability boundary. Request keys keep the source names
(``timeoutMs``, ``workspaceRoot``, ``signal``) so callers are the same on both sides.

JavaScript-specific semantics are reproduced explicitly, not approximated with Python's str methods:

* ``\\s`` and ``String.prototype.trim`` use the ECMAScript whitespace set (``_JS_WHITESPACE``), which includes NBSP and
  BOM and excludes U+001C..U+001F (Python's ``str.isspace`` includes those).
* ``parseInt(value, 10)`` reads a leading integer and ignores the rest (``"1abc"`` is 1), returns NaN otherwise.
* ``Number.isFinite`` rejects non-numbers (strings and booleans).
* The base64 payload is checked with a full-string match (JavaScript ``$`` without the multiline flag).

Declared limit: the UTF-8 decoding of a base64 payload uses ``errors="replace"``. Node's replacement count for some
invalid byte sequences can differ; the fixture uses only valid UTF-8 payloads.
"""

from __future__ import annotations

import base64
import inspect
import math
import re
from typing import Any, Awaitable, Callable, Iterable, Optional

from .js_undefined import UNDEFINED

_JS_WHITESPACE = frozenset(
    "\t\n\x0b\x0c\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_FORBIDDEN_SHELL_SYNTAX = re.compile(r"[\n\r|&;<>`$(){}]")
_BASE64_SHAPE = re.compile(r"[A-Za-z0-9+/]*={0,2}")
_DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]")
_DEFAULT_TIMEOUT_MS = 30000


def js_trim(value: str) -> str:
    start, end = 0, len(value)
    while start < end and value[start] in _JS_WHITESPACE:
        start += 1
    while end > start and value[end - 1] in _JS_WHITESPACE:
        end -= 1
    return value[start:end]


def js_trim_end(value: str) -> str:
    end = len(value)
    while end > 0 and value[end - 1] in _JS_WHITESPACE:
        end -= 1
    return value[:end]


def js_parse_int(value: Any) -> Optional[int]:
    """``parseInt(value, 10)``; None stands for NaN."""
    text = str(value)
    i = 0
    while i < len(text) and text[i] in _JS_WHITESPACE:
        i += 1
    sign = 1
    if i < len(text) and text[i] in "+-":
        sign = -1 if text[i] == "-" else 1
        i += 1
    start = i
    while i < len(text) and "0" <= text[i] <= "9":
        i += 1
    if i == start:
        return None
    return sign * int(text[start:i])


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def js_truthy(value: Any) -> bool:
    if value is None or value is False or value is UNDEFINED:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0 and not (isinstance(value, float) and math.isnan(value))
    if isinstance(value, str):
        return value != ""
    return True


def create_mini_swe_command_broker(
    *,
    boundary: Any,
    allowed_commands: Iterable[str] = (),
    max_timeout_ms: float = _DEFAULT_TIMEOUT_MS,
) -> Callable[[dict], Awaitable[dict]]:
    if boundary is None or not callable(getattr(boundary, "run_command", None)):
        raise TypeError("mini-swe command broker requires a SMAG capability boundary")

    allow = set(allowed_commands)

    async def broker(request: Optional[dict] = None) -> dict:
        request = {} if request is None else request
        command_text = request.get("command")
        if not isinstance(command_text, str) or not js_trim(command_text):
            raise TypeError("mini-swe command must be a non-empty string")

        if js_truthy(request.get("cwd")) and request.get("cwd") != ".":
            raise RuntimeError("mini-swe command cwd override is not authorized")

        if _FORBIDDEN_SHELL_SYNTAX.search(command_text):
            return _denied(command_text, "compound shell syntax is not authorized")

        try:
            argv = parse_command_line(command_text)
        except ValueError as error:
            return _denied(command_text, str(error))

        if not argv:
            return _denied(command_text, "empty command")
        command, args = argv[0], argv[1:]

        if command.startswith("smag-"):
            return await _execute_virtual_command(boundary, command, args)

        if command not in allow:
            return _denied(command_text, "command is not allowlisted: " + command)

        for arg in args:
            if _looks_like_host_path_escape(arg):
                return _denied(command_text, "argument may escape staging workspace: " + arg)

        requested = request.get("timeoutMs")
        requested_timeout = max(1, requested) if _is_finite_number(requested) else max_timeout_ms
        timeout_ms = min(requested_timeout, max_timeout_ms)

        return await boundary.run_command(command, args, timeout_ms, request.get("signal"))

    return broker


def parse_command_line(text: str) -> list:
    """Split a command line. Raises ValueError for an unterminated quote or escape."""
    argv: list = []
    current = ""
    quote: Optional[str] = None
    escaping = False

    for char in js_trim(text):
        if escaping:
            current += char
            escaping = False
            continue
        if char == "\\" and quote != "'":
            escaping = True
            continue
        if quote is not None:
            if char == quote:
                quote = None
            else:
                current += char
            continue
        if char in ("'", '"'):
            quote = char
            continue
        if char in _JS_WHITESPACE:
            if current:
                argv.append(current)
                current = ""
            continue
        current += char

    if escaping:
        raise ValueError("unterminated escape in command")
    if quote is not None:
        raise ValueError("unterminated quote in command")
    if current:
        argv.append(current)
    return argv


def _looks_like_host_path_escape(arg: str) -> bool:
    if not arg:
        return False
    if arg == ".." or arg.startswith("../") or arg.startswith("..\\") or "/../" in arg or "\\..\\" in arg:
        return True
    if _DRIVE_PATH.match(arg):
        return True
    if arg.startswith("/") or arg.startswith("\\\\"):
        return True
    if arg.startswith("file://"):
        return True
    return False


def _denied(command: str, reason: str) -> dict:
    return {
        "ok": False,
        "command": command,
        "args": [],
        "code": None,
        "kind": "denied",
        "stdout": "",
        "stderr": "",
        "error": reason,
    }


def create_isolated_mini_swe_command_broker(
    *,
    runner: Any,
    attestation: Any,
    max_timeout_ms: float = _DEFAULT_TIMEOUT_MS,
) -> Callable[[dict], Awaitable[Any]]:
    if not callable(runner):
        raise TypeError("isolated mini-swe broker requires runner")

    validate_isolation_attestation(attestation)

    async def isolated_broker(request: Optional[dict] = None) -> Any:
        request = {} if request is None else request
        command = request.get("command")
        if not isinstance(command, str) or not js_trim(command):
            raise TypeError("mini-swe command must be a non-empty string")
        if js_truthy(request.get("cwd")) and request.get("cwd") != ".":
            raise RuntimeError("mini-swe command cwd override is not authorized")

        requested = request.get("timeoutMs")
        requested_timeout = max(1, requested) if _is_finite_number(requested) else max_timeout_ms
        timeout_ms = min(requested_timeout, max_timeout_ms)

        result = runner({
            "command": command,
            "workspaceRoot": request.get("workspaceRoot"),
            "cwd": ".",
            "timeoutMs": timeout_ms,
            "signal": request.get("signal"),
            "network": "deny",
            "credentials": "filtered",
        })
        if inspect.isawaitable(result):
            result = await result
        return result

    return isolated_broker


def validate_isolation_attestation(attestation: Any) -> None:
    if not isinstance(attestation, dict):
        raise TypeError("isolated mini-swe broker requires isolation attestation")
    if attestation.get("evidenceClass") not in ("EXECUTED", "MEASURED"):
        raise ValueError("mini-swe isolated shell requires executed/measured isolation evidence")

    capabilities = attestation.get("capabilities")
    if capabilities is None:
        capabilities = {}
    for dimension in ("filesystem", "network", "credentials"):
        if capabilities.get(dimension) is not True:
            raise ValueError("mini-swe isolated shell requires isolation capability: " + dimension)


async def _execute_virtual_command(boundary: Any, command: str, args: list) -> dict:
    if command == "smag-list":
        relative = args[0] if len(args) > 0 else "."
        depth_raw = args[1] if len(args) > 1 else "3"
        depth = js_parse_int(depth_raw)
        if depth is None or depth < 0 or depth > 8:
            return _denied(command, "smag-list depth must be an integer between 0 and 8")
        return await boundary.list_files(relative, depth)

    if command == "smag-read":
        relative = args[0] if len(args) > 0 else None
        if not relative:
            return _denied(command, "smag-read requires a path")
        start_raw = args[1] if len(args) > 1 else None
        end_raw = args[2] if len(args) > 2 else None
        start = None if start_raw is None else js_parse_int(start_raw)
        end = None if end_raw is None else js_parse_int(end_raw)
        if start_raw is not None and (start is None or start < 1):
            return _denied(command, "smag-read start line must be a positive integer")
        if end_raw is not None and (end is None or end < 1):
            return _denied(command, "smag-read end line must be a positive integer")
        return await boundary.read_file(relative, start, end)

    if command == "smag-search":
        pattern_b64 = args[0] if len(args) > 0 else None
        if not pattern_b64:
            return _denied(command, "smag-search requires a base64 pattern")
        relative = args[1] if len(args) > 1 else "."
        return await boundary.search(decode_base64(pattern_b64), relative)

    if command == "smag-write-b64":
        relative = args[0] if len(args) > 0 else None
        content_b64 = args[1] if len(args) > 1 else None
        if not relative or content_b64 is None:
            return _denied(command, "smag-write-b64 requires path and base64 content")
        return await boundary.write_file(relative, decode_base64(content_b64))

    if command == "smag-replace-b64":
        relative = args[0] if len(args) > 0 else None
        old_b64 = args[1] if len(args) > 1 else None
        new_b64 = args[2] if len(args) > 2 else None
        if not relative or old_b64 is None or new_b64 is None:
            return _denied(command, "smag-replace-b64 requires path, old base64 and new base64")
        return await boundary.replace_text(relative, decode_base64(old_b64), decode_base64(new_b64))

    if command == "smag-submit":
        if len(args) > 1:
            return _denied(command, "smag-submit accepts at most one base64 summary")
        summary = decode_base64(args[0]) if len(args) == 1 else ""
        return {
            "ok": True,
            "output": "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\n" + summary,
            "returncode": 0,
        }

    return _denied(command, "unknown SMAG virtual command: " + command)


def decode_base64(value: Any) -> str:
    if not isinstance(value, str) or not _BASE64_SHAPE.fullmatch(value) or len(value) % 4 != 0:
        raise ValueError("invalid base64 payload")
    return base64.b64decode(value, validate=True).decode("utf-8", errors="replace")
