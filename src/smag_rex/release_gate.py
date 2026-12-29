"""Release gate: evaluates release controls into PASS, BLOCKED or FAILED_CONFIGURATION.

Port of the donor's ``release-gate.mjs`` (``evaluateReleaseGate``, ``createReleaseControl``). A control is
PASS only when it was executed; a PASS that was not executed is a configuration failure. Percentages use the
donor's ``Number(x.toFixed(2))`` rounding, reproduced with decimal half-up on the exact binary value.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

DIMENSIONS = (
    "DOCUMENTATION",
    "CODE_INSPECTION",
    "STATIC_CHECKS",
    "UNIT",
    "INTEGRATION",
    "REPRESENTATIVE_E2E",
    "SECURITY",
    "EVIDENCE_REVIEW",
    "REPRODUCIBILITY",
)
FACTUAL_STATES = frozenset(
    ("PASS", "NOT_APPLICABLE", "NOT_CONFIGURED", "NOT_EXECUTED", "BLOCKED_EXTERNAL", "BLOCKED_DEPENDENCY", "FAILED")
)
EXECUTED_OR_EXPLICITLY_BLOCKED = frozenset(("PASS", "FAILED", "BLOCKED_EXTERNAL", "BLOCKED_DEPENDENCY"))


def evaluate_release_gate(controls: Any = None) -> dict[str, Any]:
    if controls is None:
        controls = []
    if not isinstance(controls, list):
        raise ValueError("release controls must be an array")

    normalized = [normalize_control(c) for c in controls]
    duplicate_ids = _find_duplicate_ids(normalized)
    if duplicate_ids:
        return _configuration_failure(normalized, f"duplicate control ids: {', '.join(duplicate_ids)}")

    unclassified = [c for c in normalized if c["status"] not in FACTUAL_STATES]
    false_passes = [c for c in normalized if c["status"] == "PASS" and c["executed"] is not True]
    applicable = [c for c in normalized if c["status"] != "NOT_APPLICABLE"]
    critical_applicable = [c for c in applicable if c["critical"]]
    critical_executed_or_blocked = [c for c in critical_applicable if c["status"] in EXECUTED_OR_EXPLICITLY_BLOCKED]
    release_blocking = [c for c in normalized if c["blocking"] and c["status"] not in ("PASS", "NOT_APPLICABLE")]

    missing_dimensions = [d for d in DIMENSIONS if not any(c["dimension"] == d for c in normalized)]
    unknown_dimensions = [c for c in normalized if c["dimension"] not in DIMENSIONS]

    configuration_errors: list[str] = []
    if unclassified:
        configuration_errors.append(f"unclassified controls: {', '.join(c['id'] for c in unclassified)}")
    if unknown_dimensions:
        configuration_errors.append(
            "unknown dimensions: " + ", ".join(f"{c['id']}:{c['dimension']}" for c in unknown_dimensions)
        )
    if missing_dimensions:
        configuration_errors.append(f"missing dimensions: {', '.join(missing_dimensions)}")
    if false_passes:
        configuration_errors.append(f"false PASS controls: {', '.join(c['id'] for c in false_passes)}")

    metrics = {
        "controlsTotal": len(normalized),
        "controlsClassified": len(normalized) - len(unclassified),
        "applicableControls": len(applicable),
        "criticalApplicableControls": len(critical_applicable),
        "criticalExecutedOrExplicitlyBlocked": len(critical_executed_or_blocked),
        "criticalFalsePass": sum(1 for c in false_passes if c["critical"]),
        "unclassifiedReleaseControls": len(unclassified),
        "applicableControlsClassifiedPct": _percentage(
            len(applicable) - sum(1 for c in unclassified if c["status"] != "NOT_APPLICABLE"), len(applicable)
        ),
        "criticalExecutedOrExplicitlyBlockedPct": _percentage(
            len(critical_executed_or_blocked), len(critical_applicable)
        ),
    }

    if configuration_errors:
        return {
            "decision": "FAILED_CONFIGURATION",
            "reasons": configuration_errors,
            "controls": normalized,
            "releaseBlocking": release_blocking,
            "metrics": metrics,
            "missingDimensions": missing_dimensions,
        }

    if release_blocking:
        return {
            "decision": "BLOCKED",
            "reasons": [
                f"{c['id']}: {c['status']}" + (f" — {c['reason']}" if "reason" in c else "") for c in release_blocking
            ],
            "controls": normalized,
            "releaseBlocking": release_blocking,
            "metrics": metrics,
            "missingDimensions": [],
        }

    return {
        "decision": "PASS",
        "reasons": [],
        "controls": normalized,
        "releaseBlocking": [],
        "metrics": metrics,
        "missingDimensions": [],
    }


def create_release_control(input_: Any = None) -> dict[str, Any]:
    return normalize_control(input_ if input_ is not None else {})


def normalize_control(input_: Any) -> dict[str, Any]:
    if not isinstance(input_, dict):
        raise ValueError("release control must be an object")
    cid = input_.get("id")
    if not isinstance(cid, str) or not cid.strip():
        raise ValueError("release control id must be a non-empty string")
    dimension = input_.get("dimension")
    if not isinstance(dimension, str) or not dimension.strip():
        raise ValueError(f"release control {cid} dimension must be a non-empty string")
    status = input_.get("status")
    if not isinstance(status, str) or not status.strip():
        raise ValueError(f"release control {cid} status must be a non-empty string")
    for flag in ("critical", "blocking", "executed"):
        if input_.get(flag) is not None and not isinstance(input_.get(flag), bool):
            raise ValueError(f"release control {cid} {flag} must be boolean")

    control = {
        "id": cid.strip(),
        "dimension": dimension.strip(),
        "status": status.strip(),
        "critical": input_.get("critical") is not False,
        "blocking": input_.get("blocking") is not False,
        "executed": input_.get("executed") is True,
    }
    # The donor leaves unset optional fields undefined; JSON-equivalent output omits them.
    for key in ("evidenceClass", "reason"):
        value = _normalize_optional(input_.get(key))
        if value is not None:
            control[key] = value
    return control


def _configuration_failure(controls: list[dict[str, Any]], reason: str) -> dict[str, Any]:
    return {
        "decision": "FAILED_CONFIGURATION",
        "reasons": [reason],
        "controls": controls,
        "releaseBlocking": [],
        "metrics": {
            "controlsTotal": len(controls),
            "controlsClassified": 0,
            "applicableControls": 0,
            "criticalApplicableControls": 0,
            "criticalExecutedOrExplicitlyBlocked": 0,
            "criticalFalsePass": 0,
            "unclassifiedReleaseControls": len(controls),
            "applicableControlsClassifiedPct": 0,
            "criticalExecutedOrExplicitlyBlockedPct": 0,
        },
        "missingDimensions": list(DIMENSIONS),
    }


def _find_duplicate_ids(controls: list[dict[str, Any]]) -> list[str]:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for c in controls:
        if c["id"] in seen:
            duplicates.add(c["id"])
        seen.add(c["id"])
    return sorted(duplicates)


def _percentage(numerator: int, denominator: int) -> float:
    if denominator == 0:
        return 100
    value = numerator / denominator * 100
    # JS toFixed(2) rounds ties toward the larger value; Decimal of a float is its exact binary value.
    return float(Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _normalize_optional(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()
