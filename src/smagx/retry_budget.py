"""Bounded retry and budget authority, ported from smag-governance/src/retry-budget.mjs.

Budget states: NOT_CONFIGURED, EVALUATED, UNKNOWN (a configured dimension cannot be measured or the input is invalid),
EXCEEDED (a limit or credit state blocks continuation). Limits are never invented or reset silently.

``run_with_retry`` runs at most ``maxAttempts`` attempts. Time comes from an injected clock. The budget is checked
before every attempt. The optional no-progress detector is evaluated only when another retry would otherwise occur.

Port notes (ADR-0021):
* JavaScript ``undefined`` and ``null`` are both absent here, except where the source distinguishes them: a present
  ``providerCreditState`` of ``None`` is invalid (the source's default applies only to undefined), and ``maxAttempts``
  of ``None`` takes the default (``??``).
* ``if (opts.budget)`` is a truthiness test in JavaScript, where ``{}`` is truthy; the port tests ``is not None``.
* ``toFixed(4)`` rounds exact ties up (``ROUND_HALF_UP`` on the binary value), not half-even as ``%.4f`` does.
* ``Math.max(0, NaN)`` is NaN in JavaScript; ``_max_zero`` keeps that.
"""

from __future__ import annotations

import inspect
import math
import time
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Awaitable, Callable, Optional

from .no_progress import MAX_SAFE_INTEGER, _is_safe_integer, evaluate_no_progress
from .mini_swe_command_broker import js_trim

_NOT_CONFIGURED = "NOT_CONFIGURED"
_CREDIT_STATES = {"NOT_CONFIGURED", "AVAILABLE", "EXHAUSTED", "UNKNOWN"}


def _is_finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _js_number(value: float) -> str:
    from .no_progress import js_number_string

    return js_number_string(value)


def _to_fixed_4(value: float) -> str:
    """JavaScript Number.prototype.toFixed(4) for finite values: exact ties round up in magnitude."""
    sign = "-" if value < 0 else ""
    quantized = abs(Decimal(value)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    return sign + format(quantized, "f")


def _max_zero(value: float) -> float:
    if isinstance(value, float) and math.isnan(value):
        return value
    return max(0, value)


def _numeric_dimension(limit_name: str, limit: Any, measurement: Any, unknown_flag: str, fmt: Callable[[Any], str]) -> Optional[dict]:
    if limit is None:
        return None
    if measurement is None:
        return {
            "status": "UNKNOWN",
            "withinBudget": False,
            "reason": limit_name + " limit configured but measurement is unknown",
            unknown_flag: True,
        }
    if measurement >= limit:
        return {
            "status": "EXCEEDED",
            "withinBudget": False,
            "reason": limit_name + " " + fmt(measurement) + " >= limit " + fmt(limit),
        }
    return None


def evaluate_budget(opts: Optional[dict] = None) -> dict:
    o = opts or {}
    max_cost = o.get("maxCostUsd")
    current_cost = o.get("currentCostUsd")
    max_tokens = o.get("maxTokens")
    used_tokens = o.get("usedTokens")
    max_turns = o.get("maxTurns")
    used_turns = o.get("usedTurns")
    max_elapsed = o.get("maxElapsedMs")
    current_elapsed = o.get("currentElapsedMs")
    credit = o.get("providerCreditState", _NOT_CONFIGURED)

    has_limit = (
        max_cost is not None
        or max_tokens is not None
        or max_turns is not None
        or max_elapsed is not None
        or credit != _NOT_CONFIGURED
    )
    if not has_limit:
        return {"status": "NOT_CONFIGURED", "reason": "no budget limits or provider-credit state configured"}

    invalid = _validate_budget_inputs(o, credit)
    if invalid:
        return {"status": "UNKNOWN", "withinBudget": False, "reason": invalid, "invalidMeasurement": True}

    if credit == "EXHAUSTED":
        return {"status": "EXCEEDED", "withinBudget": False, "reason": "provider credit exhausted", "providerCreditState": credit}
    if credit == "UNKNOWN":
        return {"status": "UNKNOWN", "withinBudget": False, "reason": "provider credit state is unknown", "providerCreditState": credit}

    for dimension in (
        _numeric_dimension("cost", max_cost, current_cost, "unknownCost", lambda v: "$" + _to_fixed_4(v)),
        _numeric_dimension("tokens", max_tokens, used_tokens, "unknownTokens", lambda v: _js_number(v)),
        _numeric_dimension("turns", max_turns, used_turns, "unknownTurns", lambda v: _js_number(v)),
        _numeric_dimension("elapsed ms", max_elapsed, current_elapsed, "unknownElapsedTime", lambda v: _js_number(v) + "ms"),
    ):
        if dimension is not None:
            return dimension

    return {"status": "EVALUATED", "withinBudget": True, "providerCreditState": credit}


def build_budget_gate(opts: Optional[dict] = None) -> Optional[dict]:
    state = evaluate_budget(opts)
    if state["status"] == "NOT_CONFIGURED":
        return None
    if state["status"] in ("EXCEEDED", "UNKNOWN"):
        return {"evaluated": True, "passed": False, "reason": state["reason"], "budgetStatus": state["status"]}
    return {"evaluated": True, "passed": True, "budgetStatus": state["status"]}


async def run_with_retry(supervise_once: Callable[..., Awaitable[dict]], opts: Optional[dict] = None) -> dict:
    o = opts or {}
    max_attempts = o.get("maxAttempts")
    if max_attempts is None:
        max_attempts = 1
    invalid_attempts = _validate_max_attempts(max_attempts)
    if invalid_attempts:
        return {
            "finalDecision": "BLOCKED",
            "reason": invalid_attempts,
            "attempts": [],
            "totalAttempts": 0,
            "retryConfigurationInvalid": True,
        }

    progress = _validate_progress_config(o.get("progress"))
    if progress.get("error"):
        return {
            "finalDecision": "BLOCKED",
            "reason": progress["error"],
            "attempts": [],
            "totalAttempts": 0,
            "progressConfigurationInvalid": True,
            "progressState": progress["state"],
        }

    should_retry = o.get("shouldRetry") or _default_should_retry
    clock = o["clock"] if callable(o.get("clock")) else time.time
    started_at = clock()
    if not _is_finite(started_at):
        return {
            "finalDecision": "BLOCKED",
            "reason": "retry clock must return a finite timestamp",
            "attempts": [],
            "totalAttempts": 0,
            "retryConfigurationInvalid": True,
        }

    budget = o.get("budget")
    attempts: list = []
    progress_fingerprints: list = []
    progress_responses: list = []

    def with_responses(record: dict) -> dict:
        if progress_responses:
            record["progressResponses"] = progress_responses
        return record

    attempt = 1
    while attempt <= max_attempts:
        if budget is not None:
            now = clock()
            if not _is_finite(now) or now < started_at:
                return with_responses({
                    "finalDecision": "BLOCKED",
                    "reason": "retry clock produced invalid elapsed time",
                    "attempts": attempts,
                    "totalAttempts": len(attempts),
                    "budgetUnknown": True,
                })
            elapsed_input = (now - started_at) if budget.get("maxElapsedMs") is not None else budget.get("currentElapsedMs")
            budget_state = evaluate_budget({**budget, "currentElapsedMs": elapsed_input})
            if budget_state["status"] in ("EXCEEDED", "UNKNOWN"):
                last = attempts[-1] if attempts else None
                record = {
                    "finalDecision": "BLOCKED",
                    "reason": "budget " + budget_state["status"].lower() + " before attempt " + str(attempt) + ": " + budget_state["reason"],
                    "attempts": attempts,
                    "totalAttempts": len(attempts),
                    "budgetExceeded": budget_state["status"] == "EXCEEDED",
                    "budgetUnknown": budget_state["status"] == "UNKNOWN",
                    "budgetState": budget_state,
                }
                if last is not None and last["result"].get("finalDecision") == "PASS":
                    record["priorPass"] = True
                return with_responses(record)

        result = await _call(supervise_once, attempt, attempts)
        prior = len(attempts)
        attempt_record = {
            "attempt": attempt,
            "result": result,
            "provenance": {
                "attemptNumber": attempt,
                "priorAttempts": prior,
                "elapsedMsAtCompletion": _max_zero(clock() - started_at),
            },
        }
        attempts.append(attempt_record)

        if result.get("finalDecision") == "PASS":
            return with_responses({
                "finalDecision": "PASS",
                "attempts": attempts,
                "totalAttempts": attempt,
                "elapsedMs": _max_zero(clock() - started_at),
            })

        retryable = attempt < max_attempts and bool(await _call(should_retry, result, attempt))
        if retryable and progress["enabled"]:
            try:
                # The source calls the fingerprint synchronously; a returned promise is not awaited and is
                # reported as an invalid fingerprint by the detector.
                fingerprint = progress["fingerprint"]({"result": result, "attempt": attempt, "attempts": list(attempts)})
            except Exception as error:  # noqa: BLE001 - mirrors the source's catch-all
                reason = "progress measurement failed after attempt " + str(attempt) + ": " + str(error)
                return with_responses({
                    "finalDecision": "BLOCKED",
                    "reason": reason,
                    "attempts": attempts,
                    "totalAttempts": len(attempts),
                    "elapsedMs": _max_zero(clock() - started_at),
                    "progressUnknown": True,
                    "progressState": {"status": "UNKNOWN", "blocked": True, "reason": reason},
                })

            progress_fingerprints.append(fingerprint)
            progress_state = evaluate_no_progress(progress_fingerprints, progress["maxConsecutiveIdentical"])
            if isinstance(fingerprint, str) and js_trim(fingerprint) != "":
                attempt_record["provenance"]["progressFingerprint"] = fingerprint

            if progress_state.get("blocked"):
                if progress_state["status"] == "NO_PROGRESS" and progress["onNoProgress"] is not None:
                    try:
                        response = await _call(progress["onNoProgress"], {
                            "attempt": attempt,
                            "result": result,
                            "attempts": list(attempts),
                            "progressState": dict(progress_state),
                        })
                    except Exception as error:  # noqa: BLE001
                        return with_responses({
                            "finalDecision": "BLOCKED",
                            "reason": "no-progress response failed after attempt " + str(attempt) + ": " + str(error),
                            "attempts": attempts,
                            "totalAttempts": len(attempts),
                            "elapsedMs": _max_zero(clock() - started_at),
                            "noProgressDetected": True,
                            "progressResponseFailed": True,
                            "progressState": progress_state,
                        })

                    if not isinstance(response, dict) or response.get("action") not in ("BLOCK", "CONTINUE"):
                        return with_responses({
                            "finalDecision": "BLOCKED",
                            "reason": "invalid no-progress response after attempt " + str(attempt) + ": expected BLOCK or CONTINUE",
                            "attempts": attempts,
                            "totalAttempts": len(attempts),
                            "elapsedMs": _max_zero(clock() - started_at),
                            "noProgressDetected": True,
                            "progressResponseInvalid": True,
                            "progressState": progress_state,
                        })

                    recorded = {"attempt": attempt, "action": response["action"]}
                    response_reason = response.get("reason")
                    if isinstance(response_reason, str) and response_reason:
                        recorded["reason"] = response_reason
                    progress_responses.append(recorded)
                    attempt_record["provenance"]["noProgressResponse"] = response["action"]

                    if response["action"] == "CONTINUE":
                        progress_fingerprints.clear()
                    else:
                        reason = (
                            "no-progress policy blocked after attempt " + str(attempt) + ": " + response_reason
                            if isinstance(response_reason, str) and response_reason
                            else "progress no_progress after attempt " + str(attempt) + ": " + progress_state["reason"]
                        )
                        return {
                            "finalDecision": "BLOCKED",
                            "reason": reason,
                            "attempts": attempts,
                            "totalAttempts": len(attempts),
                            "elapsedMs": _max_zero(clock() - started_at),
                            "noProgressDetected": True,
                            "progressState": progress_state,
                            "progressResponses": progress_responses,
                        }
                else:
                    record = {
                        "finalDecision": "BLOCKED",
                        "reason": "progress " + progress_state["status"].lower() + " after attempt " + str(attempt) + ": " + progress_state["reason"],
                        "attempts": attempts,
                        "totalAttempts": len(attempts),
                        "elapsedMs": _max_zero(clock() - started_at),
                        "progressState": progress_state,
                    }
                    if progress_state["status"] == "NO_PROGRESS":
                        record["noProgressDetected"] = True
                    if progress_state["status"] == "UNKNOWN":
                        record["progressUnknown"] = True
                    if progress_state["status"] == "INVALID_CONFIGURATION":
                        record["progressConfigurationInvalid"] = True
                    return with_responses(record)

        if retryable:
            attempt += 1
            continue
        break

    last = attempts[-1] if attempts else None
    final = last["result"].get("finalDecision") if last is not None else None
    return with_responses({
        "finalDecision": final if final is not None else "INTERNAL_FAILURE",
        "attempts": attempts,
        "totalAttempts": len(attempts),
        "elapsedMs": _max_zero(clock() - started_at),
    })


async def _call(fn: Callable[..., Any], *args: Any) -> Any:
    value = fn(*args)
    if inspect.isawaitable(value):
        value = await value
    return value


def _default_should_retry(result: dict, *_: Any) -> bool:
    return result.get("finalDecision") == "RUNTIME_FAILED"


def _validate_max_attempts(value: Any) -> Optional[str]:
    if not _is_safe_integer(value) or value < 1:
        return "maxAttempts must be a finite positive safe integer"
    return None


def _validate_progress_config(progress: Any) -> dict:
    if progress is None:
        return {"enabled": False}
    if not isinstance(progress, dict):
        return {"enabled": False, "error": "progress must be an object when configured", "state": {"status": "INVALID_CONFIGURATION", "blocked": True}}
    fingerprint = progress.get("fingerprint")
    if not callable(fingerprint):
        return {
            "enabled": False,
            "error": "progress.fingerprint must be a function when no-progress detection is configured",
            "state": {"status": "INVALID_CONFIGURATION", "blocked": True},
        }
    on_no_progress = progress.get("onNoProgress")
    if on_no_progress is not None and not callable(on_no_progress):
        return {
            "enabled": False,
            "error": "progress.onNoProgress must be a function when configured",
            "state": {"status": "INVALID_CONFIGURATION", "blocked": True},
        }
    mci = progress.get("maxConsecutiveIdentical")
    if mci is None:
        mci = 2
    state = evaluate_no_progress([], mci)
    if state["status"] == "INVALID_CONFIGURATION":
        return {"enabled": False, "error": state["reason"], "state": state}
    return {"enabled": True, "fingerprint": fingerprint, "onNoProgress": on_no_progress, "maxConsecutiveIdentical": mci}


def _validate_budget_inputs(o: dict, credit: Any) -> Optional[str]:
    for name in ("maxCostUsd", "currentCostUsd", "maxElapsedMs", "currentElapsedMs"):
        value = o.get(name)
        if value is not None and (not _is_finite(value) or value < 0):
            return name + " must be a finite non-negative number"
    for name in ("usedTokens", "usedTurns"):
        value = o.get(name)
        if value is not None and (not _is_safe_integer(value) or value < 0):
            return name + " must be a finite non-negative safe integer"
    for name in ("maxTokens", "maxTurns"):
        value = o.get(name)
        if value is not None and (not _is_safe_integer(value) or value < 1):
            return name + " must be a finite positive safe integer"
    if not (isinstance(credit, str) and credit in _CREDIT_STATES):
        return "providerCreditState must be NOT_CONFIGURED, AVAILABLE, EXHAUSTED, or UNKNOWN"
    return None
