"""No-progress detector and progress fingerprints, ported from smag-governance/src/no-progress.mjs.

Two functions:
* ``build_progress_fingerprint``: SHA-256 over a canonical JSON-like encoding of action, outcome and evidence.
  Key order does not matter; keys are sorted by UTF-16 code units (as JavaScript's default sort does). Unsupported
  or cyclic inputs raise instead of producing a misleading fingerprint.
* ``evaluate_no_progress``: blocks only on consecutive identical fingerprints. Fails closed on an invalid threshold or
  a missing/blank fingerprint.

Number formatting follows ECMAScript ``Number::toString`` (``js_number_string``), so the fingerprint of a number is the
same as the source's. Known limit: a string holding an unpaired surrogate is encoded by Python's ``json.dumps`` and is
not escaped as JavaScript's ``JSON.stringify`` does; such inputs are not in the fixtures.
"""

from __future__ import annotations

import hashlib
import json
import math
from decimal import Decimal
from typing import Any, Optional

from .mini_swe_command_broker import js_trim

MAX_SAFE_INTEGER = 2**53 - 1
_MISSING = object()


def js_number_string(value: float) -> str:
    """ECMAScript Number::toString for a finite number."""
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    tup = Decimal(repr(abs(float(value)))).as_tuple()
    digits = "".join(str(d) for d in tup.digits).rstrip("0") or "0"
    exponent = tup.exponent
    # Trailing zeros of the integer part are part of the exponent, not the digits.
    trailing = len("".join(str(d) for d in tup.digits)) - len("".join(str(d) for d in tup.digits).rstrip("0"))
    exponent += trailing
    k = len(digits)
    n = exponent + k  # value = 0.digits x 10^n
    if k <= n <= 21:
        body = digits + "0" * (n - k)
    elif 0 < n <= 21:
        body = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        body = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        mantissa = digits if k == 1 else digits[0] + "." + digits[1:]
        body = mantissa + "e" + ("+" if e >= 0 else "-") + str(abs(e))
    return sign + body


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _canonicalize(value: Any, seen: set) -> str:
    if value is None:
        return "null"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if _is_number(value):
        number = float(value) if isinstance(value, float) else value
        if isinstance(number, float) and not math.isfinite(number):
            raise TypeError("progress fingerprint values must be finite numbers")
        if isinstance(number, float) and number == 0:
            return "0"
        if isinstance(number, int):
            return str(number)
        return js_number_string(number)
    if not isinstance(value, (list, dict)):
        raise TypeError("unsupported progress fingerprint value type: " + type(value).__name__)

    if id(value) in seen:
        raise TypeError("cyclic progress fingerprint input is not supported")
    seen.add(id(value))
    try:
        if isinstance(value, list):
            return "[" + ",".join(_canonicalize(item, seen) for item in value) + "]"
        keys = sorted(value.keys(), key=lambda key: key.encode("utf-16-be"))
        return "{" + ",".join(json.dumps(key, ensure_ascii=False) + ":" + _canonicalize(value[key], seen) for key in keys) + "}"
    finally:
        seen.discard(id(value))


def build_progress_fingerprint(input_value: Any) -> str:
    if input_value is None or not isinstance(input_value, dict):
        raise TypeError("progress fingerprint input must be an object")
    measured = {key: input_value[key] for key in ("action", "outcome", "evidence") if key in input_value}
    if not measured:
        raise TypeError("progress fingerprint requires action, outcome, or evidence")
    canonical = _canonicalize(measured, set())
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def evaluate_no_progress(fingerprints: Any = _MISSING, max_consecutive_identical: Any = _MISSING) -> dict:
    """Detect only consecutive identical observations. A configured detector fails closed."""
    if fingerprints is _MISSING:
        fingerprints = []
    threshold = 2 if max_consecutive_identical is _MISSING else max_consecutive_identical

    if not _is_safe_integer(threshold) or threshold < 2:
        return {"status": "INVALID_CONFIGURATION", "blocked": True, "reason": "maxConsecutiveIdentical must be a safe integer >= 2"}
    if not isinstance(fingerprints, list):
        return {"status": "UNKNOWN", "blocked": True, "reason": "progress fingerprints must be an array"}
    if any(not isinstance(item, str) or js_trim(item) == "" for item in fingerprints):
        return {"status": "UNKNOWN", "blocked": True, "reason": "configured progress detector received a missing or invalid fingerprint"}
    if not fingerprints:
        return {"status": "PROGRESS_NOT_PROVEN", "consecutiveIdentical": 0, "maxConsecutiveIdentical": threshold}

    latest = fingerprints[-1]
    consecutive = 1
    for index in range(len(fingerprints) - 2, -1, -1):
        if fingerprints[index] != latest:
            break
        consecutive += 1

    if consecutive >= threshold:
        return {
            "status": "NO_PROGRESS",
            "blocked": True,
            "reason": "identical progress fingerprint repeated " + str(consecutive) + " consecutive times",
            "fingerprint": latest,
            "consecutiveIdentical": consecutive,
            "maxConsecutiveIdentical": threshold,
        }
    return {"status": "PROGRESS_NOT_PROVEN", "consecutiveIdentical": consecutive, "maxConsecutiveIdentical": threshold}


def _is_safe_integer(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return abs(value) <= MAX_SAFE_INTEGER
    if isinstance(value, float):
        return math.isfinite(value) and value.is_integer() and abs(value) <= MAX_SAFE_INTEGER
    return False
