"""Bounded retry and replan around the one-attempt supervisor, ported from supervise-retry.mjs (ADR-0029).

Declared divergences (ADR-0029):
- D-SR-1 structured clone: ``structuredClone`` is approximated for the value shapes that reach it (dict, list, str,
  number, bool, null, undefined, plus cycles). Functions and other non-plain objects raise, as in the source.
- D-SR-2 deep freeze: the source freezes the objects it hands to ``replan`` in place. The port hands over frozen
  copies (``_FrozenDict``/``_FrozenList``) that raise TypeError on mutation, which is the observable behaviour.
- D-SR-3 key order: JavaScript orders integer-like object keys first. Replan change keys are planning field names, so
  the port keeps insertion order; the forbidden-field message lists keys in insertion order.
"""

from __future__ import annotations

import inspect
from typing import Any, Callable, Optional

from .js_values import UNDEFINED, is_nullish, js_truthy, member, nullish, opt
from .no_progress import build_progress_fingerprint
from .retry_budget import run_with_retry
from .runtime_rebuild import rebuild_runtime_task_payload, strict_equal, validate_runtime_task_payload_transition

REPLAN_CHANGE_FIELDS = {"plannedInstructions", "planningProfile"}
REPLAN_RUNTIME_VIEW_FIELDS = ["executorName", "executorVersion", "command", "args"]


class _ReplanCloneError(TypeError):
    pass


class _FrozenDict(dict):
    def _readonly(self, *_args: Any, **_kwargs: Any) -> None:
        raise TypeError("Cannot modify a frozen object")

    __setitem__ = __delitem__ = update = pop = popitem = clear = setdefault = _readonly


class _FrozenList(list):
    def _readonly(self, *_args: Any, **_kwargs: Any) -> None:
        raise TypeError("Cannot modify a frozen array")

    __setitem__ = __delitem__ = append = extend = insert = pop = remove = clear = sort = reverse = _readonly
    __iadd__ = __imul__ = _readonly


def _stable_runtime(runtime: Any) -> Optional[dict]:
    if not js_truthy(runtime):
        return None
    return {
        "status": nullish(opt(runtime, "status"), None),
        "kind": nullish(opt(runtime, "kind"), None),
        "code": nullish(opt(runtime, "code"), None),
        "signal": nullish(opt(runtime, "signal"), None),
        "stdout": nullish(opt(runtime, "stdout"), None),
        "stderr": nullish(opt(runtime, "stderr"), None),
        "error": nullish(opt(runtime, "error"), None),
    }


def _stable_gate(gate: Any) -> Optional[dict]:
    if not js_truthy(gate):
        return None
    return {
        "status": nullish(opt(gate, "status"), None),
        "reason": nullish(opt(gate, "reason"), None),
        "code": nullish(opt(gate, "code"), None),
    }


def build_supervise_progress_fingerprint(input_: Any = None, result: Any = None) -> str:
    input_ = {} if input_ is None else input_
    result = {} if result is None else result
    runtime = opt(input_, "runtime")
    return build_progress_fingerprint({
        "action": {
            "command": nullish(opt(runtime, "command"), None),
            "args": nullish(opt(runtime, "args"), []),
            "plannedInstructions": nullish(opt(input_, "plannedInstructions"), None),
        },
        "outcome": {
            "finalDecision": nullish(opt(result, "finalDecision"), None),
            "reason": nullish(opt(result, "reason"), None),
        },
        "evidence": {
            "runtime": _stable_runtime(opt(result, "runtime")),
            "audit": _stable_gate(opt(result, "auditResult")),
            "stagingAcceptance": _stable_gate(opt(result, "stagingAcceptance")),
            "adequacy": _stable_gate(opt(result, "adequacyResult")),
            "promotion": _stable_gate(opt(result, "promotionResult")),
            "targetAcceptance": _stable_gate(opt(result, "targetAcceptance")),
            "rollback": _stable_gate(opt(result, "rollbackResult")),
        },
    })


def _attempt_projection(entry: dict) -> dict:
    result = nullish(entry.get("result"), {})
    if not isinstance(result, dict):
        result = {}
    return {
        "attempt": entry.get("attempt"),
        "finalDecision": nullish(result.get("finalDecision"), None),
        "reason": nullish(result.get("reason"), None),
        "runtime": _stable_runtime(result.get("runtime")),
        "auditResult": _stable_gate(result.get("auditResult")),
        "stagingAcceptance": _stable_gate(result.get("stagingAcceptance")),
        "targetAcceptance": _stable_gate(result.get("targetAcceptance")),
        "provenance": entry.get("provenance", UNDEFINED),
    }


def _retry_projection(retry_result: dict, replan_state: dict) -> dict:
    out: dict = {
        "finalDecision": retry_result.get("finalDecision", UNDEFINED),
        "reason": retry_result.get("reason", UNDEFINED),
        "totalAttempts": retry_result.get("totalAttempts", UNDEFINED),
        "elapsedMs": retry_result.get("elapsedMs", UNDEFINED),
        "attempts": [_attempt_projection(a) for a in retry_result.get("attempts", [])],
    }
    for flag in ("noProgressDetected", "progressUnknown", "progressConfigurationInvalid",
                 "progressResponseFailed", "progressResponseInvalid"):
        if retry_result.get(flag) is True:
            out[flag] = True
    for key in ("progressState", "progressResponses", "budgetState"):
        if js_truthy(retry_result.get(key)):
            out[key] = retry_result[key]
    if retry_result.get("budgetExceeded") is True:
        out["budgetExceeded"] = True
    if retry_result.get("budgetUnknown") is True:
        out["budgetUnknown"] = True
    if replan_state["replans"]:
        out["replans"] = replan_state["replans"]
    for flag, key in (("limitReached", "replanLimitReached"), ("failed", "replanFailed"),
                      ("invalid", "replanInvalid"), ("authorityViolation", "replanAuthorityViolation"),
                      ("runtimeRebuildFailed", "runtimeRebuildFailed")):
        if replan_state[flag]:
            out[key] = True
    return out


def _invalid_retry_result(reason: str) -> dict:
    return {
        "finalDecision": "BLOCKED",
        "reason": reason,
        "retry": {
            "finalDecision": "BLOCKED",
            "reason": reason,
            "totalAttempts": 0,
            "attempts": [],
            "progressConfigurationInvalid": True,
        },
    }


def _clone_value(value: Any, label: str, memo: Optional[dict] = None) -> Any:
    """structuredClone for plain data (D-SR-1). Undefined stays undefined; functions and other objects raise."""
    if value is UNDEFINED or value is None or isinstance(value, (bool, int, float, str)):
        return value
    memo = {} if memo is None else memo
    if id(value) in memo:
        return memo[id(value)]
    if isinstance(value, dict):
        copy: dict = {}
        memo[id(value)] = copy
        for key, item in value.items():
            copy[key] = _clone_value(item, label, memo)
        return copy
    if isinstance(value, list):
        copy_list: list = []
        memo[id(value)] = copy_list
        copy_list.extend(_clone_value(item, label, memo) for item in value)
        return copy_list
    raise _ReplanCloneError(f"{label} could not be safely cloned: {type(value).__name__} is not cloneable")


def _clone_or_undefined(value: Any, label: str) -> Any:
    if value is UNDEFINED:
        return UNDEFINED
    return _clone_value(value, label)


def _deep_freeze_strict(value: Any, seen: Optional[dict] = None) -> Any:
    if not isinstance(value, (dict, list)):
        return value
    seen = {} if seen is None else seen
    if id(value) in seen:
        return seen[id(value)]
    if isinstance(value, dict):
        frozen_dict = _FrozenDict()
        seen[id(value)] = frozen_dict
        for key, item in value.items():
            dict.__setitem__(frozen_dict, key, _deep_freeze_strict(item, seen))
        return frozen_dict
    frozen_list = _FrozenList()
    seen[id(value)] = frozen_list
    list.extend(frozen_list, (_deep_freeze_strict(item, seen) for item in value))
    return frozen_list


def _runtime_planning_view(runtime: Any) -> Any:
    if is_nullish(runtime):
        return runtime
    if not isinstance(runtime, dict):
        raise TypeError("replan runtime context must be an object")
    view: dict = {}
    for key in REPLAN_RUNTIME_VIEW_FIELDS:
        if key in runtime:
            view[key] = _clone_or_undefined(runtime[key], f"replan runtime.{key}")
    return _deep_freeze_strict(view)


def _replan_view(input_: Any) -> dict:
    view = {
        "workUnitId": opt(input_, "workUnitId"),
        "targetWorkspace": opt(input_, "targetWorkspace"),
        "runtime": _runtime_planning_view(opt(input_, "runtime")),
        "plannedInstructions": _clone_or_undefined(opt(input_, "plannedInstructions"), "replan plannedInstructions"),
        "planningProfile": _clone_or_undefined(opt(input_, "planningProfile"), "replan planningProfile"),
        "requiredCapabilities": _clone_or_undefined(opt(input_, "requiredCapabilities"), "replan requiredCapabilities"),
        "capabilityGrant": _clone_or_undefined(opt(input_, "capabilityGrant"), "replan capabilityGrant"),
        "budget": _clone_or_undefined(opt(input_, "budget"), "replan budget"),
        "policy": _clone_or_undefined(opt(input_, "policy"), "replan policy"),
        "risk": _clone_or_undefined(opt(input_, "risk"), "replan risk"),
        "approval": _clone_or_undefined(opt(input_, "approval"), "replan approval"),
        "promotionApproval": _clone_or_undefined(opt(input_, "promotionApproval"), "replan promotionApproval"),
        "isolation": _clone_or_undefined(opt(input_, "isolation"), "replan isolation"),
    }
    return _deep_freeze_strict(view)


def _validate_replan_proposal(current_input: Any, proposal: Any) -> dict:
    if not isinstance(proposal, dict):
        return {"ok": False, "reason": "replan proposal must be an object"}

    if any(key not in ("changes", "reason") for key in proposal):
        return {"ok": False, "reason": "replan proposal contains unsupported top-level fields"}
    changes = proposal.get("changes", UNDEFINED)
    if not isinstance(changes, dict):
        return {"ok": False, "reason": "replan proposal changes must be an object"}

    changed_fields = list(changes.keys())
    forbidden = [key for key in changed_fields if key not in REPLAN_CHANGE_FIELDS]
    if forbidden:
        return {
            "ok": False,
            "authorityViolation": True,
            "reason": "replan attempted to change authority-bearing or unsupported fields: " + ", ".join(forbidden),
        }
    if not changed_fields:
        return {"ok": False, "reason": "replan proposal must change at least one planning field"}

    actual = [key for key in changed_fields
              if not strict_equal(current_input.get(key, UNDEFINED), changes[key])]
    if not actual:
        return {"ok": False, "reason": "replan proposal did not change the current plan"}

    sanitized: dict = {}
    try:
        for key in actual:
            sanitized[key] = _clone_value(changes[key], f"replan changes.{key}")
    except TypeError as error:
        return {"ok": False, "reason": str(error)}

    return {"ok": True, "changedFields": actual, "input": {**current_input, **sanitized}}


def _resolve_progress(retry: dict, get_input: Callable[[], Any], replan_state: dict) -> dict:
    no_progress = retry.get("noProgress", UNDEFINED)
    if is_nullish(no_progress) or no_progress is False:
        return {"progress": None}

    config = {} if no_progress is True else no_progress
    if not isinstance(config, dict):
        return {"error": "retry.noProgress must be an object, true, or false"}

    response = nullish(config.get("response", UNDEFINED), "BLOCK")
    if response not in ("BLOCK", "REPLAN"):
        return {"error": "retry.noProgress.response must be BLOCK or REPLAN"}

    if "fingerprint" in config:
        raw = config["fingerprint"]
        if callable(raw):
            def fingerprint(context: dict) -> Any:
                return raw({**context, "input": _replan_view(get_input())})
        else:
            fingerprint = raw
    else:
        def fingerprint(context: dict) -> str:
            return build_supervise_progress_fingerprint(get_input(), context.get("result"))

    progress: dict = {
        "maxConsecutiveIdentical": nullish(config.get("maxConsecutiveIdentical", UNDEFINED), 2),
        "fingerprint": fingerprint,
    }
    if response == "BLOCK":
        return {"progress": progress}

    max_replans = nullish(config.get("maxReplans", UNDEFINED), 1)
    if not (isinstance(max_replans, int) and not isinstance(max_replans, bool) and 1 <= max_replans <= 2**53 - 1):
        return {"error": "retry.noProgress.maxReplans must be a positive safe integer for REPLAN"}
    if not callable(retry.get("replan")):
        return {"error": "retry.replan must be a function when retry.noProgress.response is REPLAN"}
    rebuild = retry.get("runtimeRebuild", UNDEFINED)
    if not is_nullish(rebuild) and not isinstance(rebuild, bool):
        return {"error": "retry.runtimeRebuild must be true or false when configured"}

    async def on_no_progress(payload: dict) -> dict:
        attempt = payload["attempt"]
        attempts = payload["attempts"]
        progress_state = payload["progressState"]
        if len(replan_state["replans"]) >= max_replans:
            replan_state["limitReached"] = True
            return {"action": "BLOCK", "reason": f"replan limit reached ({max_replans})"}

        replan_number = len(replan_state["replans"]) + 1
        try:
            proposal = retry["replan"]({
                "input": _replan_view(get_input()),
                "attempt": attempt,
                "priorAttempts": [_attempt_projection(a) for a in attempts],
                "progressState": _deep_freeze_strict(_clone_value(progress_state, "replan progressState")),
                "replanNumber": replan_number,
            })
            if inspect.isawaitable(proposal):
                proposal = await proposal
        except Exception as error:  # noqa: BLE001 - the source marks the replan failed and rethrows
            replan_state["failed"] = True
            raise RuntimeError(f"replan failed: {error}") from error

        validated = _validate_replan_proposal(get_input(), proposal)
        if not validated["ok"]:
            if validated.get("authorityViolation"):
                replan_state["authorityViolation"] = True
            else:
                replan_state["invalid"] = True
            raise RuntimeError(validated["reason"])

        next_input = validated["input"]
        runtime_rebuilt = False
        if rebuild is True:
            try:
                rebuilt = rebuild_runtime_task_payload(opt(get_input(), "runtime"), next_input["plannedInstructions"])
                transition = validate_runtime_task_payload_transition(
                    opt(get_input(), "runtime"), rebuilt, next_input["plannedInstructions"])
                if transition["status"] != "PASS":
                    raise RuntimeError(transition["reason"])
                next_input = {**next_input, "runtime": rebuilt}
                runtime_rebuilt = True
            except Exception as error:  # noqa: BLE001 - the source marks the rebuild failed and rethrows
                replan_state["runtimeRebuildFailed"] = True
                raise RuntimeError(f"runtime rebuild failed: {error}") from error

        replan_state["currentInput"] = next_input
        record: dict = {"replanNumber": replan_number, "afterAttempt": attempt,
                        "changedFields": validated["changedFields"]}
        if runtime_rebuilt:
            record["runtimeRebuilt"] = True
        replan_state["replans"].append(record)
        return {
            "action": "CONTINUE",
            "reason": (f"replan {replan_number} applied with trusted runtime rebuild" if runtime_rebuilt
                       else f"replan {replan_number} applied"),
        }

    progress["onNoProgress"] = on_no_progress
    return {"progress": progress}


async def supervise_with_retry(supervise_fn: Callable[..., Any], input_: Any, options: Optional[dict] = None) -> dict:
    """Layer bounded retry authority around supervise(); REPLAN may change planning fields only (ADR-0029)."""
    options = {} if options is None else options
    retry = options.get("retry")
    if is_nullish(retry):
        outcome = supervise_fn(input_, options)
        return await outcome if inspect.isawaitable(outcome) else outcome

    if not isinstance(retry, dict):
        return _invalid_retry_result("retry must be an object when configured")

    replan_state: dict = {
        "currentInput": input_,
        "replans": [],
        "limitReached": False,
        "failed": False,
        "invalid": False,
        "authorityViolation": False,
        "runtimeRebuildFailed": False,
    }

    def get_input() -> Any:
        return replan_state["currentInput"]

    resolved = _resolve_progress(retry, get_input, replan_state)
    if "error" in resolved:
        return _invalid_retry_result(resolved["error"])

    async def attempt_once(attempt: int, prior_attempts: list) -> dict:
        retry_context = {"attempt": attempt, "priorAttempts": [_attempt_projection(a) for a in prior_attempts]}
        try:
            outcome = supervise_fn({**get_input(), "retryContext": retry_context}, options)
            return await outcome if inspect.isawaitable(outcome) else outcome
        except Exception as error:  # noqa: BLE001 - the source reports any attempt exception as INTERNAL_FAILURE
            return {"finalDecision": "INTERNAL_FAILURE", "reason": str(error)}

    run_opts: dict = {
        "maxAttempts": nullish(retry.get("maxAttempts", UNDEFINED), 1),
        "progress": resolved["progress"],
    }
    for key in ("shouldRetry", "budget", "clock"):
        if not is_nullish(retry.get(key, UNDEFINED)):
            run_opts[key] = retry[key]

    retry_result = await run_with_retry(attempt_once, run_opts)

    attempts = retry_result.get("attempts", [])
    last = attempts[-1].get("result") if attempts else None
    projected = dict(last) if isinstance(last, dict) else {}
    projected["finalDecision"] = retry_result["finalDecision"]
    if js_truthy(retry_result.get("reason")):
        projected["reason"] = retry_result["reason"]
    projected["retry"] = _retry_projection(retry_result, replan_state)
    return projected
