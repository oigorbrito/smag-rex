"""Isolation requirement preparation, ported from smag-governance/src/isolation.mjs (ADR-0026).

The provider is a callback that returns the runtime it prepared and a self-reported attestation. The gate checks that
every required capability is attested true and that the attestation is backed by EXECUTED or MEASURED evidence.
It does not verify the attestation: trust in the provider is an explicit assumption, recorded in ADR-0026.

Python divergence (D-ISO-1): a provider is any object with an ``id`` attribute and an async ``prepare`` method, or a dict
with those keys. JavaScript ``undefined`` and ``null`` are both absent in Python; the port treats both as absent, except
where the source distinguishes an explicit ``null`` provider from a missing one (the default provider applies only to
a missing argument, and the fixtures record the explicit-null case).
"""

from __future__ import annotations

from typing import Any, Optional

from .js_values import is_nullish
from .mini_swe_command_broker import js_trim

DIMENSIONS = ("filesystem", "network", "credentials")
STRONG_EVIDENCE = frozenset({"EXECUTED", "MEASURED"})
_MISSING = object()


class _NativeProvider:
    id = "native-process"

    async def prepare(self, args: dict) -> dict:
        return {
            "runtime": args["runtime"],
            "attestation": {
                "provider": "native-process",
                "capabilities": {"filesystem": False, "network": False, "credentials": False},
                "evidenceClass": "CODE_CONFIRMED",
                "reason": "plain child_process execution provides no host containment guarantees",
            },
        }


def create_native_isolation_provider() -> _NativeProvider:
    return _NativeProvider()


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def _provider_id(provider: Any) -> str:
    """JavaScript ``provider?.id ?? "NOT_CONFIGURED"``: an empty string id is kept."""
    value = _get(provider, "id") if provider is not None else None
    return "NOT_CONFIGURED" if value is None else value


async def prepare_isolation_execution(requirement: Any, provider: Any = _MISSING, runtime: Any = None, context: Optional[dict] = None) -> dict:
    if provider is _MISSING:
        provider = create_native_isolation_provider()
    context = {} if context is None else context

    if is_nullish(requirement):  # JavaScript requirement == null: undefined and null both mean not configured
        return {
            "status": "NOT_CONFIGURED",
            "required": False,
            "provider": _provider_id(provider),
            "requiredCapabilities": [],
            "satisfiedCapabilities": [],
            "missingCapabilities": [],
            "runtime": runtime,
        }

    normalized = normalize_requirement(requirement)
    if not normalized["ok"]:
        return _blocked(provider, [], normalized["reason"], runtime)

    value = normalized["value"]
    required_capabilities = [name for name in DIMENSIONS if value[name] is True]
    requires_isolation = value["required"] or len(required_capabilities) > 0

    if not requires_isolation:
        return {
            "status": "NOT_REQUIRED",
            "required": False,
            "provider": _provider_id(provider),
            "requiredCapabilities": required_capabilities,
            "satisfiedCapabilities": [],
            "missingCapabilities": [],
            "runtime": runtime,
        }

    if not required_capabilities:
        return _blocked(provider, [], "isolation.required=true requires at least one explicit capability", runtime)

    prepare = _get(provider, "prepare") if provider is not None else None
    if prepare is None or not callable(prepare):
        return _blocked(provider, required_capabilities, "required isolation provider cannot enforce runtime preparation", runtime)

    try:
        prepared = await prepare({"requirement": value, "runtime": runtime, "context": context})
    except Exception as error:  # noqa: BLE001 - the source reports any preparation error as BLOCKED
        return _blocked(provider, required_capabilities, f"isolation provider preparation failed: {error}", runtime)

    prepared_runtime = _get(prepared, "runtime")
    command = _get(prepared_runtime, "command") if prepared_runtime is not None else None
    if not prepared_runtime or not isinstance(command, str) or not js_trim(command):
        return _blocked(provider, required_capabilities, "isolation provider did not return an executable runtime", runtime)

    attestation = _get(prepared, "attestation")
    attested = _normalize_string(_get(attestation, "provider"))
    provider_id = attested if attested is not None else _provider_id(provider)
    sanitized = _sanitize_attestation(attestation)

    if value["provider"] and value["provider"] != provider_id:
        blocked_result = _blocked({"id": provider_id}, required_capabilities,
                                  f"required isolation provider {value['provider']} but active provider is {provider_id}", runtime)
        blocked_result.update(_attestation_field(sanitized))
        return blocked_result

    capabilities = _get(attestation, "capabilities") or {}
    satisfied = [name for name in required_capabilities if _get(capabilities, name) is True]
    missing = [name for name in required_capabilities if _get(capabilities, name) is not True]

    if missing:
        return {
            "status": "BLOCKED_DEPENDENCY",
            "required": True,
            "provider": provider_id,
            "requiredCapabilities": required_capabilities,
            "satisfiedCapabilities": satisfied,
            "missingCapabilities": missing,
            "reason": "isolation provider does not enforce required capabilities: " + ", ".join(missing),
            **_attestation_field(sanitized),
            "runtime": runtime,
        }

    evidence_class = sanitized["evidenceClass"] if sanitized is not None else "NOT_ESTABLISHED"
    if evidence_class not in STRONG_EVIDENCE:
        return {
            "status": "BLOCKED_DEPENDENCY",
            "required": True,
            "provider": provider_id,
            "requiredCapabilities": required_capabilities,
            "satisfiedCapabilities": satisfied,
            "missingCapabilities": [],
            "unverifiedCapabilities": list(required_capabilities),
            "reason": f"isolation capabilities are not backed by executed/measured evidence: {evidence_class}",
            **_attestation_field(sanitized),
            "runtime": runtime,
        }

    return {
        "status": "PASS",
        "required": True,
        "provider": provider_id,
        "requiredCapabilities": required_capabilities,
        "satisfiedCapabilities": satisfied,
        "missingCapabilities": [],
        **_attestation_field(sanitized),
        "runtime": prepared_runtime,
    }


def _blocked(provider: Any, missing: list, reason: str, runtime: Any) -> dict:
    return {
        "status": "BLOCKED_DEPENDENCY",
        "required": True,
        "provider": _provider_id(provider),
        "requiredCapabilities": list(missing),
        "satisfiedCapabilities": [],
        "missingCapabilities": list(missing),
        "reason": reason,
        "runtime": runtime,
    }


def normalize_requirement(value: Any) -> dict:
    if not isinstance(value, dict):
        return {"ok": False, "reason": "isolation requirement must be an object"}
    if value.get("required") is not None and not isinstance(value.get("required"), bool):
        return {"ok": False, "reason": "isolation.required must be boolean"}

    normalized: dict = {"required": value.get("required") is True, "provider": None,
                        "filesystem": False, "network": False, "credentials": False}
    if value.get("provider") is not None:
        provider = _normalize_string(value.get("provider"))
        if not provider:
            return {"ok": False, "reason": "isolation.provider must be a non-empty string"}
        normalized["provider"] = provider

    for dimension in DIMENSIONS:
        if value.get(dimension) is None:
            continue
        if not isinstance(value.get(dimension), bool):
            return {"ok": False, "reason": f"isolation.{dimension} must be boolean"}
        normalized[dimension] = value[dimension]
    return {"ok": True, "value": normalized}


def _sanitize_attestation(attestation: Any) -> Optional[dict]:
    if not isinstance(attestation, dict):
        return None
    capabilities = _get(attestation, "capabilities")
    sanitized = {
        "provider": _normalize_string(_get(attestation, "provider")) or "NOT_CONFIGURED",
        "capabilities": {name: _get(capabilities, name) is True for name in DIMENSIONS},
        "evidenceClass": _normalize_string(_get(attestation, "evidenceClass")) or "NOT_ESTABLISHED",
    }
    reason = _normalize_string(_get(attestation, "reason"))
    if reason is not None:  # JavaScript leaves the key undefined, so JSON output omits it
        sanitized["reason"] = reason
    return sanitized


def _normalize_string(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not js_trim(value):
        return None
    return js_trim(value)


async def evaluate_isolation_requirement(requirement: Any, provider: Any = _MISSING) -> dict:
    """Decision-only helper. The supervisor must use ``prepare_isolation_execution`` so the prepared runtime is executed."""
    result = await prepare_isolation_execution(requirement, provider, {"command": "noop", "args": []}, {"decisionOnly": True})
    result.pop("runtime", None)
    return result


def _attestation_field(sanitized: Optional[dict]) -> dict:
    """An absent attestation is an undefined property in the source, so the key is omitted."""
    return {} if sanitized is None else {"attestation": sanitized}
