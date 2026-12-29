"""Supervisor decision modules: completion, dispatch authority and definition validation.

Ported from smag-governance/src/supervisor-completion.mjs, supervisor-authority.mjs and
supervisor-build-validation.mjs. These are pure decisions. The supervise loop that calls them (supervise.mjs) is not
ported (see ADR-0022).

Port notes (ADR-0022):
* JavaScript ``??`` is ``_nullish``; ``||`` and truthiness are ``js_truthy``; string conversion in messages is
  ``js_str``, so a number mode prints as the source prints it.
* A missing key and a null value are treated alike where the source treats them alike (``== null`` checks).
* Only plain dicts and lists are accepted as objects, as in the source's ``typeof`` checks.
* The environment policy check runs the POSIX environment builder (ADR-0006); the source's platform option is not
  represented, and the fixtures were recorded for ``platform: linux``.
"""

from __future__ import annotations

import sys
from typing import Any, Mapping, Optional

from .mini_swe_command_broker import js_trim, js_truthy
from .no_progress import js_number_string
from .path_policy import validate_policy_shape
from .process_runner import PolicyError, build_child_environment
from .retry_budget import build_budget_gate

COMPLETION_MODE_MUTATION = "mutation-or-acceptance"
COMPLETION_MODE_READ_ONLY = "read-only"

BUILD_VALIDATION_KIND = {
    "INPUT": "INPUT",
    "RUNTIME": "RUNTIME",
    "EXECUTOR": "EXECUTOR",
    "POLICY": "POLICY",
    "ACCEPTANCE": "ACCEPTANCE",
}


def _nullish(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def js_str(value: Any) -> str:
    """JavaScript template-literal conversion for the values these messages receive."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return js_number_string(value)
    if isinstance(value, int):
        return str(value)
    return str(value)


def _get(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, dict) else None


def _is_object(value: Any) -> bool:
    return isinstance(value, dict)


# --- completion -----------------------------------------------------------------------------------------------------

def evaluate_supervisor_completion(input_value: Any, result: Any) -> dict:
    if not isinstance(result, dict):
        return _unsatisfied("supervise result is missing")

    if result.get("finalDecision") != "PASS":
        return {
            "satisfied": False,
            "preserveDecision": True,
            "reason": "upstream decision is " + js_str(_nullish(result.get("finalDecision"), "UNKNOWN")),
            "evidence": _completion_evidence(result),
        }

    if _get(input_value, "dryRun") is True:
        return _satisfied("dry-run completion is governed separately", result)

    completion = _get(input_value, "completion")
    mode = _nullish(_get(completion, "mode"), COMPLETION_MODE_MUTATION)
    if mode == COMPLETION_MODE_READ_ONLY:
        if not _runtime_succeeded(result.get("runtime")):
            return _unsatisfied("read-only runtime did not complete successfully", result)
        audit_status = _get(result.get("auditResult"), "status")
        if js_truthy(audit_status) and audit_status != "PASS":
            return _unsatisfied("read-only audit did not pass", result)
        return _satisfied("explicit read-only completion contract satisfied", result)

    if mode != COMPLETION_MODE_MUTATION:
        return _unsatisfied("unsupported supervisor completion mode: " + js_str(mode), result)

    promoted = _get(result.get("promotionResult"), "status") == "PASS"
    changes = result.get("auditedChanges")
    material_changes = isinstance(changes, list) and len(changes) > 0
    staging_passed = _get(result.get("stagingAcceptance"), "status") == "PASS"
    target_passed = _get(result.get("targetAcceptance"), "status") == "PASS"

    if promoted and material_changes:
        return _satisfied("material audited changes were promoted", result)
    if staging_passed or target_passed:
        return _satisfied("deterministic acceptance evidence passed", result)
    return _unsatisfied(
        "executor completed but supervisor found no material promoted change or deterministic acceptance evidence",
        result,
    )


def apply_supervisor_completion_decision(input_value: Any, result: Any) -> dict:
    completion = evaluate_supervisor_completion(input_value, result)
    base = dict(result) if isinstance(result, dict) else {}
    if completion.get("preserveDecision") or completion.get("satisfied"):
        return {**base, "supervisorCompletion": completion}
    return {**base, "finalDecision": "UNSATISFIED", "reason": completion["reason"], "supervisorCompletion": completion}


def _satisfied(reason: str, result: Any) -> dict:
    return {"satisfied": True, "reason": reason, "evidence": _completion_evidence(result)}


def _unsatisfied(reason: str, result: Any = None) -> dict:
    return {"satisfied": False, "reason": reason, "evidence": _completion_evidence(result if result is not None else {})}


def _runtime_succeeded(runtime: Any) -> bool:
    return _get(runtime, "status") == "PASS" or _get(runtime, "ok") is True


def _completion_evidence(result: Any) -> dict:
    changes = result.get("auditedChanges") if isinstance(result, dict) else None
    return {
        "runtimeOk": _runtime_succeeded(result.get("runtime") if isinstance(result, dict) else None),
        "auditedChangeCount": len(changes) if isinstance(changes, list) else 0,
        "promotionStatus": _nullish(_get(result.get("promotionResult") if isinstance(result, dict) else None, "status"), "NOT_RECORDED"),
        "stagingAcceptanceStatus": _nullish(_get(result.get("stagingAcceptance") if isinstance(result, dict) else None, "status"), "NOT_CONFIGURED"),
        "targetAcceptanceStatus": _nullish(_get(result.get("targetAcceptance") if isinstance(result, dict) else None, "status"), "NOT_CONFIGURED"),
    }


# --- authority ------------------------------------------------------------------------------------------------------

RAW_BUDGET_KEYS = {
    "maxCostUsd", "currentCostUsd", "maxTokens", "usedTokens", "maxTurns", "usedTurns",
    "maxElapsedMs", "currentElapsedMs", "providerCreditState",
}


def _normalize_list(value: Any, name: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise TypeError(name + " must be an array")
    normalized: list = []
    for item in value:
        if not isinstance(item, str) or js_trim(item) == "":
            raise TypeError(name + " entries must be non-empty strings")
        if item not in normalized:
            normalized.append(item)
    return normalized


def evaluate_capability_grant(required_capabilities: Any = None, grant: Any = None) -> dict:
    try:
        required = _normalize_list(required_capabilities, "requiredCapabilities")
        if grant is None:
            if not required:
                return {"status": "NOT_CONFIGURED", "allowed": True, "requiredCapabilities": []}
            return {
                "status": "BLOCK",
                "allowed": False,
                "reason": "capabilities required but no capability grant configured",
                "missingCapabilities": required,
            }
        mode = _get(grant, "mode")
        if mode is not None and mode != "allowlist":
            return {"status": "BLOCK", "allowed": False, "invalidConfiguration": True, "reason": "capability grant mode must be allowlist"}
        allow = _normalize_list(_get(grant, "allow"), "capabilityGrant.allow")
        deny = _normalize_list(_get(grant, "deny"), "capabilityGrant.deny")
    except TypeError as error:
        return {"status": "BLOCK", "allowed": False, "invalidConfiguration": True, "reason": str(error)}

    overlap = [capability for capability in allow if capability in deny]
    if overlap:
        return {
            "status": "BLOCK",
            "allowed": False,
            "invalidConfiguration": True,
            "reason": "capabilities cannot be both allowed and denied: " + ", ".join(overlap),
        }

    missing = [capability for capability in required if capability not in allow or capability in deny]
    if missing:
        return {
            "status": "BLOCK",
            "allowed": False,
            "reason": "required capabilities not granted: " + ", ".join(missing),
            "missingCapabilities": missing,
            "grantedCapabilities": allow,
        }

    return {
        "status": "PASS",
        "allowed": True,
        "requiredCapabilities": required,
        "grantedCapabilities": allow,
        "deniedCapabilities": deny,
    }


def derive_child_capability_grant(parent_grant: Any, requested: Any = None) -> dict:
    decision = evaluate_capability_grant(requested if requested is not None else [], parent_grant)
    if decision["status"] != "PASS":
        return decision
    return {**decision, "grant": {"mode": "allowlist", "allow": list(decision["requiredCapabilities"])}}


def resolve_budget_gate(budget: Any) -> Any:
    # Source: `if (!budget) return null`. Any falsy value (undefined, null, 0, "", false) means no gate.
    if not js_truthy(budget):
        return None
    if not isinstance(budget, dict):
        # Object.hasOwn / Object.keys on a non-object truthy value never reports an evaluated, passed or raw field.
        return budget
    if "evaluated" in budget or "passed" in budget:
        return budget
    if any(key in RAW_BUDGET_KEYS for key in budget):
        return build_budget_gate(budget)
    return budget


def evaluate_dispatch_authority(
    required_capabilities: Any = None,
    capability_grant: Any = None,
    budget: Any = None,
) -> dict:
    capability_result = evaluate_capability_grant(required_capabilities, capability_grant)

    if capability_result["status"] == "BLOCK":
        return {
            "status": "BLOCK",
            "finalDecision": "BLOCKED",
            "reason": capability_result["reason"],
            "capabilityResult": capability_result,
            "budgetGate": resolve_budget_gate(budget),
        }

    gate = resolve_budget_gate(budget)
    if _get(gate, "evaluated") is True and _get(gate, "passed") is False:
        return {
            "status": "BLOCK",
            "finalDecision": "BLOCKED",
            "reason": _nullish(_get(gate, "reason"), "budget blocked"),
            "capabilityResult": capability_result,
            "budgetGate": gate,
        }

    return {"status": "PASS", "capabilityResult": capability_result, "budgetGate": gate}


# --- definition validation ------------------------------------------------------------------------------------------

class SupervisorDefinitionValidationError(Exception):
    def __init__(self, message: str, kind: str = BUILD_VALIDATION_KIND["INPUT"], field: Optional[str] = None):
        super().__init__(message)
        self.name = "SupervisorDefinitionValidationError"
        self.kind = kind
        self.field = field


def validate_supervisor_definition(
    input_value: Any,
    executor: Any = None,
    *,
    parent_env: Optional[Mapping[str, str]] = None,
) -> dict:
    if not _is_object(input_value):
        _fail("supervisor input is required", "INPUT", "input")

    target = input_value.get("targetWorkspace")
    if not isinstance(target, str) or js_trim(target) == "":
        _fail("targetWorkspace is required before supervisor readiness", "INPUT", "targetWorkspace")

    runtime = input_value.get("runtime")
    _validate_runtime(runtime, parent_env)
    _validate_executor_binding(executor)
    _validate_policy(input_value.get("policy"))
    _validate_acceptance(input_value.get("acceptance"), parent_env)

    return {
        "targetWorkspace": target,
        "runtimeCommand": runtime["command"],
        "executorId": _nullish(_get(executor, "id"), runtime.get("executorName")),
        "policyValidated": True,
        "acceptanceValidated": True,
    }


def _validate_runtime(runtime: Any, parent_env: Any) -> None:
    if not _is_object(runtime):
        _fail("runtime must be bound before supervisor readiness", "RUNTIME", "runtime")
    command = runtime.get("command")
    if not isinstance(command, str) or js_trim(command) == "":
        _fail("runtime command must be bound before supervisor readiness", "RUNTIME", "runtime.command")
    _validate_args(runtime.get("args"), "runtime.args", "RUNTIME")
    _validate_timeout(runtime.get("timeoutMs"), "runtime.timeoutMs", "RUNTIME")
    _validate_environment(runtime, "runtime", "RUNTIME", parent_env)


def _validate_executor_binding(executor: Any) -> None:
    if executor is None:
        return
    if not _is_object(executor):
        _fail("executor binding must be an object", "EXECUTOR", "executor")
    if executor.get("status") != "READY":
        _fail(
            "executor " + js_str(_nullish(executor.get("id"), "unknown")) + " is " + js_str(_nullish(executor.get("status"), "UNKNOWN"))
            + ": " + js_str(_nullish(executor.get("reason"), "not ready")),
            "EXECUTOR",
            "executor.status",
        )


def _validate_policy(policy: Any) -> None:
    result = validate_policy_shape(_nullish(policy, {}))
    if not result["ok"]:
        _fail(_nullish(result.get("reason"), "invalid policy"), "POLICY", "policy")


def _validate_acceptance(acceptance: Any, parent_env: Any) -> None:
    if acceptance is None:
        return
    if not _is_object(acceptance):
        _fail("acceptance must be an object", "ACCEPTANCE", "acceptance")
    for phase in ("staging", "target"):
        spec = acceptance.get(phase)
        if spec is None:
            continue
        prefix = "acceptance." + phase
        if not _is_object(spec):
            _fail(prefix + " must be an object", "ACCEPTANCE", prefix)
        command = spec.get("command")
        if not isinstance(command, str) or js_trim(command) == "":
            _fail(prefix + ".command must be a non-empty string", "ACCEPTANCE", prefix + ".command")
        _validate_args(spec.get("args"), prefix + ".args", "ACCEPTANCE")
        _validate_timeout(spec.get("timeoutMs"), prefix + ".timeoutMs", "ACCEPTANCE")
        _validate_environment(spec, prefix, "ACCEPTANCE", parent_env)


def _validate_args(args: Any, field: str, kind: str) -> None:
    if args is None:
        return
    if not isinstance(args, list) or any(not isinstance(arg, str) for arg in args):
        _fail(field + " must be an array of strings", kind, field)


def _validate_timeout(timeout: Any, field: str, kind: str) -> None:
    if timeout is None:
        return
    finite = isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout == timeout and abs(timeout) != float("inf")
    if not finite or timeout < 0:
        _fail(field + " must be a finite non-negative number", kind, field)


def _validate_environment(spec: dict, prefix: str, kind: str, parent_env: Any) -> None:
    mode = _nullish(spec.get("envMode"), "minimal")
    try:
        build_child_environment(
            mode=mode,
            parent_env=parent_env if parent_env is not None else None,
            explicit_env=spec.get("env"),
            allow=spec.get("envAllow"),
        )
    except PolicyError as error:
        _fail(prefix + " environment policy is invalid: " + str(error), kind, prefix + ".envMode")


def _fail(message: str, kind: str, field: Optional[str]) -> None:
    raise SupervisorDefinitionValidationError(message, kind, field)
