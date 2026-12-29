"""JavaScript value semantics shared by the evidence and harness ports (ADR-0027).

``UNDEFINED`` (from provenance) is JavaScript undefined; ``None`` is null. Property access follows JavaScript:
``opt`` is ``obj?.key`` (undefined for null/undefined objects), ``member`` is ``obj.key`` (throws TypeError on
null/undefined). Primitives and arrays yield undefined for named properties, as in JavaScript.
"""

from __future__ import annotations

import math
from typing import Any

from .mini_swe_command_broker import js_truthy
from .no_progress import js_number_string
from .js_undefined import UNDEFINED
from .provenance import _to_utf8_bytes

__all__ = ["UNDEFINED", "is_nullish", "opt", "member", "nullish", "js_truthy", "js_string", "js_utf8", "js_num",
           "is_finite_number", "is_positive_integer", "utf16_sort_key"]


def is_nullish(value: Any) -> bool:
    return value is None or value is UNDEFINED


def opt(obj: Any, key: str) -> Any:
    """JavaScript ``obj?.key``."""
    if is_nullish(obj):
        return UNDEFINED
    if isinstance(obj, dict):
        return obj.get(key, UNDEFINED)
    return UNDEFINED


def member(obj: Any, key: str) -> Any:
    """JavaScript ``obj.key``: throws TypeError when ``obj`` is null or undefined."""
    if is_nullish(obj):
        kind = "null" if obj is None else "undefined"
        raise TypeError(f"Cannot read properties of {kind} (reading '{key}')")
    return opt(obj, key)


def nullish(value: Any, default: Any) -> Any:
    """JavaScript ``value ?? default``."""
    return default if is_nullish(value) else value


def js_string(value: Any) -> str:
    """JavaScript ``String(value)`` for the value kinds the fixtures use."""
    if value is None:
        return "null"
    if value is UNDEFINED:
        return "undefined"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and math.isnan(value):
            return "NaN"
        if isinstance(value, float) and math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return js_number_string(value) if value != 0 else "0"
    if isinstance(value, list):
        return ",".join("" if is_nullish(item) else js_string(item) for item in value)
    return "[object Object]"


def js_utf8(text: str) -> bytes:
    """Node's UTF-8 encoding of a JavaScript string (lone surrogates become U+FFFD)."""
    return _to_utf8_bytes(text)


def js_num(value: Any) -> float:
    """JavaScript ToNumber for the values a numeric comparison receives in these ports."""
    if is_nullish(value):
        return 0.0 if value is None else math.nan
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return math.nan


def is_finite_number(value: Any) -> bool:
    """JavaScript ``Number.isFinite``: only real numbers, never booleans or numeric strings."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def is_positive_integer(value: Any) -> bool:
    """JavaScript ``Number.isInteger(value) && value > 0``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and float(value).is_integer() and value > 0


def utf16_sort_key(text: str) -> bytes:
    """Default JavaScript ``Array.prototype.sort`` order (UTF-16 code units)."""
    return text.encode("utf-16-be", "surrogatepass")
