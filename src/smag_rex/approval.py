"""Durable approval grants, ported from smag-governance/src/approval.mjs (ADR-0024).

Parity surface: ``create_approval_context``, ``evaluate_durable_approval``, ``build_approval_grant``,
``approval_binding_id``. Hashes use ``provenance.hash_structured``, which reproduces the source's canonical string.

Dates: the source uses ``Date.parse``. This port implements the ECMAScript Date Time String Format (the form
``Date.prototype.toISOString`` emits, including expanded years and an offset or local time), with V8's range
behaviour inside that grammar (day 1..31 rolls over, ``24:00:00`` is the next midnight). Any other string, such as
RFC 2822 or ``+0100`` offsets, yields NaN and therefore BLOCK. This is fail-closed. The divergence is recorded in
ADR-0024 with the source outcome in the fixture.
"""

from __future__ import annotations

import hashlib
import math
import re
import time
from typing import Any, Optional

from .mini_swe_command_broker import js_trim, js_truthy
from .no_progress import js_number_string
from .js_primitives import nullish
from .provenance import UNDEFINED, _get, _is_object, hash_structured

_KINDS = ("execution", "promotion")
_ES_DATE = re.compile(
    r"^(?P<year>[+-]\d{6}|\d{4})"
    r"(?:-(?P<month>\d{2})(?:-(?P<day>\d{2}))?)?"
    r"(?:T(?P<hour>\d{2}):(?P<minute>\d{2})(?::(?P<second>\d{2})(?:\.(?P<frac>\d+))?)?"
    r"(?P<tz>Z|[+-]\d{2}:\d{2})?)?$"
)
_MAX_TIME = 8.64e15


class ApprovalError(ValueError):
    """Raised where the source throws (``normalizeRequiredString``, ``resolveNow``, missing context)."""


def _js_str(value: Any) -> str:
    """JavaScript String() for the values that reach a template string here."""
    if value is None:
        return "null"
    if value is UNDEFINED:
        return "undefined"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return js_number_string(float(value)) if not isinstance(value, int) or abs(value) > 2**53 else str(value)
    raise ApprovalError("unsupported template value")


def _days_from_civil(y: int, m: int, d: int) -> int:
    y -= m <= 2
    era = (y if y >= 0 else y - 399) // 400
    yoe = y - era * 400
    doy = (153 * (m + (-3 if m > 2 else 9)) + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def js_date_parse(value: Any) -> float:
    """Date.parse for the ECMAScript Date Time String Format. Returns a number or NaN."""
    text = _js_str(value) if not isinstance(value, str) else value
    match = _ES_DATE.match(text)
    if not match:
        return math.nan
    year = int(match.group("year"))
    if match.group("year").startswith("-") and year == 0:
        return math.nan
    month = int(match.group("month") or 1)
    day = int(match.group("day") or 1)
    if not 1 <= month <= 12 or not 1 <= day <= 31:
        return math.nan
    has_time = match.group("hour") is not None
    hour = int(match.group("hour") or 0)
    minute = int(match.group("minute") or 0)
    second = int(match.group("second") or 0)
    frac = match.group("frac") or ""
    ms = int((frac + "000")[:3]) if frac else 0
    if hour > 24 or minute > 59 or second > 59 or (hour == 24 and (minute or second or ms)):
        return math.nan
    days = _days_from_civil(year, month, 1) + (day - 1)
    t = days * 86400000 + hour * 3600000 + minute * 60000 + second * 1000 + ms
    tz = match.group("tz")
    if tz == "Z":
        pass
    elif tz:
        sign = 1 if tz[0] == "+" else -1
        offset = (int(tz[1:3]) * 60 + int(tz[4:6])) * 60000
        t -= sign * offset
    elif has_time:
        t -= time.localtime(t / 1000).tm_gmtoff * 1000
    if abs(t) > _MAX_TIME:
        return math.nan
    return float(t)


def _normalize_required_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not js_trim(value):
        raise ApprovalError(f"{field} must be a non-empty string")
    return js_trim(value)


def _normalize_baseline(value: Any) -> Optional[dict]:
    if value is None or value is UNDEFINED or not _is_object(value):
        return None
    return {"head": nullish(_get(value, "head"), None), "fingerprint": nullish(_get(value, "fingerprint"), None)}


def _normalize_changes(changes: Any) -> list:
    if not isinstance(changes, list):
        return []
    out = []
    for entry in changes:
        change = _get(entry, "change")
        if change is UNDEFINED or change is None:
            change = entry
        out.append({
            "kind": nullish(_get(change, "kind"), None),
            "path": nullish(_get(change, "path"), None),
            "oldPath": nullish(_get(change, "oldPath"), None),
            "newPath": nullish(_get(change, "newPath"), None),
        })
    return out


def create_approval_context(input_value: Any = None) -> dict:
    input_value = {} if input_value is None else input_value
    context = {
        "workUnitId": _normalize_required_string(_get(input_value, "workUnitId"), "workUnitId"),
        "baselineHashSha256": hash_structured(_normalize_baseline(_get(input_value, "baselineIdentity"))),
        "policyHashSha256": hash_structured(nullish(_get(input_value, "policy"), None)),
    }
    changes = _get(input_value, "auditedChanges")
    context["diffHashSha256"] = UNDEFINED if changes is None or changes is UNDEFINED else hash_structured(_normalize_changes(changes))
    return context


def _validate_grant_shape(grant: Any, kind: str) -> Optional[str]:
    if not _is_object(grant) or isinstance(grant, list):
        return "approval grant must be an object"
    for field in ("approvalId", "approverIdentity", "workUnitId", "baselineHashSha256", "policyHashSha256", "approvedAt"):
        value = _get(grant, field)
        if not isinstance(value, str) or not js_trim(value):
            return f"approval grant {field} is required"
    if kind == "promotion":
        value = _get(grant, "diffHashSha256")
        if not isinstance(value, str) or not js_trim(value):
            return "promotion approval grant diffHashSha256 is required"
    return None


def _resolve_now(value: Any) -> float:
    if value is None or value is UNDEFINED:
        return float(time.time() * 1000)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    raise ApprovalError("approval evaluation now must be Date or finite timestamp")


def evaluate_durable_approval(approval: Any, context: dict, options: Any = None) -> dict:
    options = {} if options is None else options
    required = _get(approval, "required") is True
    if not required:
        kind = nullish(_get(approval, "kind"), "execution")
        return {"status": "NOT_CONFIGURED", "kind": kind}

    kind = nullish(_get(approval, "kind"), "execution")
    if not isinstance(kind, str) or kind not in _KINDS:
        return {"status": "BLOCK", "kind": kind, "reason": f"unsupported approval kind: {_js_str(kind)}"}

    grant = _get(approval, "grant")
    if not js_truthy(grant) or grant is UNDEFINED:
        return {"status": "PENDING_APPROVAL", "kind": kind, "reason": f"{kind} approval required"}

    malformed = _validate_grant_shape(grant, kind)
    if malformed:
        return {"status": "BLOCK", "kind": kind, "reason": malformed}

    now_ms = _resolve_now(_get(options, "now"))
    approved_at_ms = js_date_parse(_get(grant, "approvedAt"))
    if math.isnan(approved_at_ms) or approved_at_ms > now_ms:
        return {"status": "BLOCK", "kind": kind, "reason": "approval approvedAt is invalid or in the future"}

    expires_at = _get(grant, "expiresAt")
    if expires_at is not None and expires_at is not UNDEFINED:
        expires_at_ms = js_date_parse(expires_at)
        if math.isnan(expires_at_ms):
            return {"status": "BLOCK", "kind": kind, "reason": "approval expiresAt is invalid"}
        if expires_at_ms <= now_ms:
            return {"status": "BLOCK", "kind": kind, "reason": "approval expired"}

    mismatches: list = []
    _compare(mismatches, "workUnitId", _get(grant, "workUnitId"), context.get("workUnitId"))
    _compare(mismatches, "baselineHashSha256", _get(grant, "baselineHashSha256"), context.get("baselineHashSha256"))
    _compare(mismatches, "policyHashSha256", _get(grant, "policyHashSha256"), context.get("policyHashSha256"))
    if kind == "promotion":
        _compare(mismatches, "diffHashSha256", _get(grant, "diffHashSha256"), context.get("diffHashSha256", UNDEFINED))

    if mismatches:
        return {
            "status": "BLOCK",
            "kind": kind,
            "approvalId": _get(grant, "approvalId"),
            "approverIdentity": _get(grant, "approverIdentity"),
            "reason": "stale or mismatched approval binding: " + ", ".join(mismatches),
            "mismatches": mismatches,
        }

    return {
        "status": "APPROVED",
        "kind": kind,
        "approvalId": _get(grant, "approvalId"),
        "approverIdentity": _get(grant, "approverIdentity"),
        "approvedAt": _get(grant, "approvedAt"),
        "expiresAt": expires_at,
        "binding": {
            "workUnitId": context.get("workUnitId"),
            "baselineHashSha256": context.get("baselineHashSha256"),
            "policyHashSha256": context.get("policyHashSha256"),
            "diffHashSha256": context.get("diffHashSha256", UNDEFINED) if kind == "promotion" else UNDEFINED,
        },
    }


def _compare(mismatches: list, field: str, actual: Any, expected: Any) -> None:
    if actual is UNDEFINED or expected is UNDEFINED:
        if actual is not expected:
            mismatches.append(field)
    elif actual != expected:
        mismatches.append(field)


def build_approval_grant(input_value: Any = None) -> dict:
    context = _get(input_value, "context")
    if not js_truthy(context) or context is UNDEFINED:
        raise ApprovalError("approval context required")
    kind = nullish(_get(input_value, "kind"), "execution")
    approved_at = _get(input_value, "approvedAt")
    if approved_at is None or approved_at is UNDEFINED:
        approved_at = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".000Z"
    approval_id = _normalize_required_string(_get(input_value, "approvalId"), "approvalId")
    approver = _normalize_required_string(_get(input_value, "approverIdentity"), "approverIdentity")
    grant = {
        "approvalId": approval_id,
        "approverIdentity": approver,
        "workUnitId": context.get("workUnitId"),
        "baselineHashSha256": context.get("baselineHashSha256"),
        "policyHashSha256": context.get("policyHashSha256"),
    }
    grant["diffHashSha256"] = (
        _normalize_required_string(context.get("diffHashSha256", UNDEFINED), "diffHashSha256") if kind == "promotion" else UNDEFINED
    )
    grant["approvedAt"] = approved_at
    grant["expiresAt"] = _get(input_value, "expiresAt")
    return grant


def approval_binding_id(context: dict) -> str:
    diff = context.get("diffHashSha256", UNDEFINED)
    diff_text = "" if diff is None or diff is UNDEFINED else _js_str(diff)
    text = f"{_js_str(context.get('workUnitId', UNDEFINED))}\n{_js_str(context.get('baselineHashSha256', UNDEFINED))}\n{_js_str(context.get('policyHashSha256', UNDEFINED))}\n{diff_text}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
