"""Executor routing policy, ported from smag-governance/src/executor-routing-policy.mjs.

Only one automatic route exists: bounded multi-file repair (R2) may prefer
swe-agent, and only when experimental donor routing is explicitly enabled.
Everything else is INSUFFICIENT_EVIDENCE with no preferred executor.
Explicit overrides always win and disable fallback.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Optional

ROUTING_EVIDENCE_CLASS = {"R2_BOUNDED_MULTI_FILE_REPAIR": "R2_BOUNDED_MULTI_FILE_REPAIR"}

ROUTING_REASON = {
    "EXPLICIT_OVERRIDE": "EXPLICIT_OVERRIDE",
    "R2_EVIDENCE": "R2_EVIDENCE",
    "INSUFFICIENT_EVIDENCE": "INSUFFICIENT_EVIDENCE",
    "PREFERRED_EXECUTOR_UNAVAILABLE": "PREFERRED_EXECUTOR_UNAVAILABLE",
}


def _js_number(value: Any) -> float:
    """Approximate JavaScript Number(value) for the inputs this policy accepts."""
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if text == "":
            return 0.0
        try:
            return float(text)
        except ValueError:
            return math.nan
    return math.nan


def _js_string(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _normalize_executor_id(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def classify_executor_route(metadata: Optional[Mapping[str, Any]] = None, options: Optional[Mapping[str, Any]] = None) -> dict:
    metadata = metadata or {}
    options = options or {}

    explicit = _normalize_executor_id(options.get("explicitExecutor"))
    if explicit:
        return {
            "preferredExecutor": explicit,
            "evidenceClass": None,
            "reason": ROUTING_REASON["EXPLICIT_OVERRIDE"],
            "automatic": False,
            "fallbackAllowed": False,
        }

    mutation_scope = _js_string(metadata.get("mutationScope")).upper()
    allowed_count = _js_number(metadata.get("allowedFileCount") if metadata.get("allowedFileCount") is not None else 0)
    targets_explicit = metadata.get("targetPathsAreExplicit") is True
    discovery_required = metadata.get("discoveryRequired") is True

    if (
        options.get("allowExperimentalDonorRouting") is True
        and mutation_scope == "MULTI_FILE"
        and math.isfinite(allowed_count)
        and allowed_count.is_integer()
        and allowed_count >= 2
        and targets_explicit
        and not discovery_required
    ):
        return {
            "preferredExecutor": "swe-agent",
            "evidenceClass": ROUTING_EVIDENCE_CLASS["R2_BOUNDED_MULTI_FILE_REPAIR"],
            "reason": ROUTING_REASON["R2_EVIDENCE"],
            "automatic": True,
            "fallbackAllowed": False,
        }

    return {
        "preferredExecutor": None,
        "evidenceClass": None,
        "reason": ROUTING_REASON["INSUFFICIENT_EVIDENCE"],
        "automatic": False,
        "fallbackAllowed": False,
    }


def resolve_executor_route(route: Any, discovered: Any = None) -> dict:
    if not isinstance(route, dict):
        raise TypeError("executor route is required")

    if not route.get("preferredExecutor"):
        return {**route, "selectedExecutor": None, "available": None}

    found = None
    if isinstance(discovered, list):
        for entry in discovered:
            if isinstance(entry, dict) and entry.get("id") == route["preferredExecutor"]:
                found = entry
                break

    if found is None or found.get("status") != "READY":
        status = found.get("status") if found is not None else None
        return {
            **route,
            "selectedExecutor": None,
            "available": False,
            "reason": ROUTING_REASON["PREFERRED_EXECUTOR_UNAVAILABLE"],
            "unavailableStatus": status if status is not None else "NOT_DISCOVERED",
            "unavailableReason": found.get("reason") if found is not None else None,
        }

    return {**route, "selectedExecutor": found["id"], "available": True}
