"""Mission step runner, ported from mission-runner.mjs (ADR-0032).

Declared divergences (ADR-0032):
- D-MR-1 post-save mutation (source defect preserved): the source assigns ``wu.result`` (SKIP path) and
  ``wu.warnings`` (WARN/REFRAME and blocked paths) to the Work Unit AFTER ``recordWorkUnitResult`` has saved the
  mission. ``validateMission`` rejects those keys, so the next save of the same mission in memory throws
  ``Unknown schema key in Work Unit``. The port reproduces this behaviour; it is not silently fixed. Reported upstream.
- D-MR-2 cloning: ``structuredClone`` rejects functions and symbols; ``copy.deepcopy`` does not. The fixtures use
  JSON-like planner values only, so the difference is not exercised.
- D-MR-3 error text: ``error.message || String(error)``. Python exceptions have no ``.message``; the port uses
  ``str(error)`` and falls back to the exception class name when that is empty (JavaScript ``String(new Error())`` is
  ``Error``).
- D-MR-4 numeric option: ``maxWorkUnits`` is compared as a number; non-numeric values are not coerced as JavaScript does.
- D-MR-5 timestamps: ``new Date().toISOString()`` is replaced by the injected clock (D-MS-1).
"""

from __future__ import annotations

import copy
import hashlib
import inspect
from typing import Any, Callable, Optional

from .js_values import UNDEFINED, js_string, js_truthy, nullish, opt
from .mission_state import (
    MISSION_STATUS,
    WORK_UNIT_STATUS,
    get_next_eligible_work_unit,
    _clock_value,
    load_mission,
    record_work_unit_result,
    select_and_start_next_work_unit,
)
from .operator_supervision import resolve_mission_supervision_options
from .supervise import supervise
from .supervise_retry import _deep_freeze_strict, supervise_with_retry
from .supervisor_decisions import evaluate_dispatch_authority

RAW_RETRY_BUDGET_KEYS = {
    "maxCostUsd", "currentCostUsd", "maxTokens", "usedTokens", "maxTurns", "usedTurns",
    "maxElapsedMs", "currentElapsedMs", "providerCreditState",
}


def _get(obj: Any, key: str) -> Any:
    return obj.get(key, UNDEFINED) if isinstance(obj, dict) else UNDEFINED


def _is_plain_object(value: Any) -> bool:
    return isinstance(value, dict)


def _error_message(error: BaseException) -> str:
    return str(error) or type(error).__name__


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _callable(value: Any) -> bool:
    return callable(value) and value is not UNDEFINED


def _hash_text(value: Any) -> str:
    return hashlib.sha256(js_string(value).encode("utf-8")).hexdigest()


def _clone(value: Any) -> Any:
    """structuredClone equivalent: returns plain, unfrozen containers.

    copy.deepcopy cannot be used: it rebuilds dict subclasses through __setitem__, which the frozen views reject.
    """
    if value is UNDEFINED:
        return UNDEFINED
    if isinstance(value, dict):
        return {k: _clone(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clone(v) for v in value]
    return copy.copy(value)


async def run_mission_step(mission_or_id: Any, directory: str, options: Optional[dict] = None,
                           clock: Optional[Callable[[], str]] = None) -> Optional[dict]:
    options = {} if options is None else options
    options = await resolve_mission_supervision_options(directory, options)
    supervise_fn = nullish(_get(options, "superviseFn"), supervise)

    mission = await load_mission(mission_or_id, directory, clock) if isinstance(mission_or_id, str) else mission_or_id

    executor_name = nullish(_get(options, "executorName"), "default-executor")
    wu = await select_and_start_next_work_unit(mission, directory, executor_name, clock)
    if wu is None:
        return None

    # Lightweight pre-execution deliberation
    deliberation: dict = {"decision": "PROCEED"}
    if _callable(_get(options, "deliberatorFn")):
        deliberation = await _maybe_await(options["deliberatorFn"](wu, options))

    decision = _get(deliberation, "decision")
    if decision == "SKIP":
        skip_result = {
            "finalDecision": "PASS",
            "reason": _get(deliberation, "reason") if js_truthy(_get(deliberation, "reason")) else "Skipped by deliberation",
            "executor": executor_name,
            "status": "PASS",
        }
        await record_work_unit_result(mission, wu["workUnitId"], skip_result, directory, clock)
        wu["status"] = "PASS"
        wu["result"] = skip_result  # D-MR-1: post-save mutation preserved
        return wu

    warnings: list = []
    if decision in ("WARN", "REFRAME"):
        warnings.append({"reason": _get(deliberation, "reason")})

    # Optional structured planning
    if decision == "ESCALATE_TO_STRUCTURED_PLANNING" or js_truthy(_get(options, "planningProfile")):
        if _callable(_get(options, "plannerFn")):
            wu = await _maybe_await(options["plannerFn"](wu, options))

    # Pre-dispatch authority
    try:
        if _callable(_get(options, "capabilityResolverFn")):
            capability_context = await _maybe_await(options["capabilityResolverFn"](wu, options))
        else:
            capability_context = {
                "requiredCapabilities": nullish(_get(options, "requiredCapabilities"), []),
                "capabilityGrant": nullish(_get(options, "capabilityGrant"), None),
            }
    except Exception as error:  # noqa: BLE001 - the source converts every resolver failure into BLOCKED
        reason = f"capability resolution failed: {_error_message(error)}"
        blocked = {
            "finalDecision": "BLOCKED",
            "reason": reason,
            "executor": executor_name,
            "capabilityResult": {"status": "BLOCK", "reason": reason, "resolutionFailed": True},
            "budgetResult": {"status": "NOT_EVALUATED"},
        }
        await record_work_unit_result(mission, wu["workUnitId"], blocked, directory, clock)
        if warnings:
            wu["warnings"] = warnings  # D-MR-1
        return wu

    required_capabilities = nullish(_get(capability_context, "requiredCapabilities"), [])
    capability_grant = nullish(_get(capability_context, "capabilityGrant"), None)
    raw_budget = nullish(_get(wu, "budget"), _get(options, "budget"))
    dispatch = evaluate_dispatch_authority(
        required_capabilities=required_capabilities,
        capability_grant=capability_grant,
        budget=raw_budget,
    )

    if dispatch["status"] == "BLOCK":
        blocked = {
            "finalDecision": "BLOCKED",
            "reason": dispatch["reason"],
            "executor": executor_name,
            "capabilityResult": dispatch["capabilityResult"],
            "budgetResult": nullish(dispatch.get("budgetGate"), {"status": "NOT_CONFIGURED"}),
        }
        await record_work_unit_result(mission, wu["workUnitId"], blocked, directory, clock)
        if warnings:
            wu["warnings"] = warnings  # D-MR-1
        return wu

    target_workspace = nullish(_get(wu, "targetWorkspace"), _get(options, "targetWorkspace"))
    if not js_truthy(target_workspace):
        raise ValueError("targetWorkspace is required for mission execution")

    def pick(key: str) -> Any:
        return nullish(_get(wu, key), _get(options, key))

    supervise_input = {
        "workUnitId": wu["workUnitId"],
        "targetWorkspace": target_workspace,
        "stagingRoot": _get(options, "stagingRoot"),
        "policy": pick("policy"),
        "budget": dispatch.get("budgetGate", UNDEFINED),
        "risk": pick("risk"),
        "approval": pick("approval"),
        "acceptance": pick("acceptance"),
        "promotionApproval": pick("promotionApproval"),
        "dryRun": _get(options, "dryRun"),
        "runtime": pick("runtime"),
        "isolation": pick("isolation"),
        "hooks": _get(options, "hooks"),
        "plannedInstructions": _get(wu, "plannedInstructions"),
        "planningProfile": _get(wu, "planningProfile"),
        "requiredCapabilities": required_capabilities,
        "capabilityGrant": capability_grant,
        "capabilityResult": dispatch["capabilityResult"],
    }

    super_options = _with_inherited_retry_budget(options, raw_budget)
    super_options = _with_mission_retry_replan(super_options, wu)

    try:
        if _get(options, "retry") is None or _get(options, "retry") is UNDEFINED:
            super_result = await _maybe_await(supervise_fn(supervise_input, options))
        else:
            super_result = await supervise_with_retry(supervise_fn, supervise_input, super_options)
    except Exception as error:  # noqa: BLE001 - the source converts every supervise failure into INTERNAL_FAILURE
        super_result = {
            "finalDecision": "INTERNAL_FAILURE",
            "reason": _error_message(error),
            "executor": executor_name,
        }

    retry = _get(super_result, "retry")
    if js_truthy(retry):
        _persist_retry_history(mission, wu, retry, executor_name, clock)
        total = nullish(_get(retry, "totalAttempts"), 0)
        wu["attempts"] += max(0, total - 1)

    await record_work_unit_result(mission, wu["workUnitId"], super_result, directory, clock)
    if warnings:
        wu["warnings"] = warnings  # D-MR-1
    return wu


async def run_mission_until_stop(mission_or_id: Any, directory: str, options: Optional[dict] = None,
                                 clock: Optional[Callable[[], str]] = None) -> dict:
    options = {} if options is None else options
    options = await resolve_mission_supervision_options(directory, options)
    max_work_units = nullish(_get(options, "maxWorkUnits"), 20)
    loop_count = 0
    executed: list = []

    mission = await load_mission(mission_or_id, directory, clock) if isinstance(mission_or_id, str) else mission_or_id

    while loop_count < max_work_units:
        wu = await run_mission_step(mission, directory, options, clock)
        if wu is None:
            break
        executed.append(wu)
        loop_count += 1
        if mission["status"] in (MISSION_STATUS["FAILED"], MISSION_STATUS["WAITING_APPROVAL"]):
            break
        if get_next_eligible_work_unit(mission) is None:
            break

    return {"mission": mission, "executedCount": loop_count, "executedWorkUnits": executed}


def _with_inherited_retry_budget(options: dict, raw_budget: Any) -> dict:
    retry = _get(options, "retry")
    if not _is_plain_object(retry):
        return options
    if "budget" in retry:
        return options
    if not _is_recognized_raw_budget(raw_budget):
        return options
    return {**options, "retry": {**retry, "budget": raw_budget}}


def _with_mission_retry_replan(options: dict, wu: dict) -> dict:
    retry = _get(options, "retry")
    if not _is_plain_object(retry):
        return options
    if _callable(retry.get("replan")):
        return options

    no_progress = {} if retry.get("noProgress") is True else retry.get("noProgress")
    if not _is_plain_object(no_progress):
        return options
    if nullish(no_progress.get("response", UNDEFINED), "BLOCK") != "REPLAN":
        return options
    if not _callable(_get(options, "plannerFn")):
        return options

    async def replan(args: dict) -> dict:
        planning_input = _deep_freeze_strict({
            "workUnitId": wu["workUnitId"],
            "sourceRef": nullish(_get(wu, "sourceRef"), None),
            "task": nullish(_get(wu, "task"), None),
            "summary": nullish(_get(wu, "summary"), None),
            "requirements": _clone(_get(wu, "requirements")),
            "trace": _clone(_get(wu, "trace")),
            "runtime": _clone(_get(args["input"], "runtime")),
            "plannedInstructions": _clone(_get(args["input"], "plannedInstructions")),
            "planningProfile": _clone(_get(args["input"], "planningProfile")),
        })
        planner_options = _deep_freeze_strict({
            "planningProfile": _clone(_get(options, "planningProfile")),
            "retryContext": {
                "kind": "NO_PROGRESS_REPLAN",
                "attempt": args["attempt"],
                "replanNumber": args["replanNumber"],
                "progressState": _clone(args["progressState"]),
            },
        })
        planned = await _maybe_await(options["plannerFn"](planning_input, planner_options))
        if not _is_plain_object(planned):
            raise ValueError("plannerFn replan must return an object")

        changes: dict = {}
        for key in ("plannedInstructions", "planningProfile"):
            if key in planned:
                changes[key] = planned[key]
        # An unchanged echoed runtime is ignored; a real runtime mutation is forwarded to the validator (ADR-0029).
        if "runtime" in planned and planned["runtime"] != planning_input.get("runtime", UNDEFINED):
            changes["runtime"] = planned["runtime"]

        return {"changes": changes, "reason": f"plannerFn replan {args['replanNumber']}"}

    return {**options, "retry": {**retry, "replan": replan}}


def _is_recognized_raw_budget(budget: Any) -> bool:
    if not _is_plain_object(budget):
        return False
    return any(key in RAW_RETRY_BUDGET_KEYS for key in budget)


def _persist_retry_history(mission: dict, wu: dict, retry: dict, executor_name: str,
                           clock: Optional[Callable[[], str]]) -> None:
    attempts = _get(retry, "attempts")
    if not isinstance(attempts, list) or len(attempts) == 0:
        return
    if not isinstance(mission.get("actionHistory"), list):
        mission["actionHistory"] = []

    replans_by_attempt: dict = {}
    for replan in nullish(_get(retry, "replans"), []):
        replans_by_attempt.setdefault(replan["afterAttempt"], []).append(replan)

    for attempt in attempts:
        final_decision = attempt.get("finalDecision")
        decision = final_decision if isinstance(final_decision, str) else "INTERNAL_FAILURE"
        details = [f"attempt={js_string(attempt.get('attempt'))}", f"decision={decision}"]
        if js_truthy(attempt.get("reason")):
            details.append(f"reasonHash={_hash_text(attempt.get('reason'))}")
        provenance = attempt.get("provenance")
        if _is_plain_object(provenance) and js_truthy(provenance.get("progressFingerprint")):
            details.append(f"progressFingerprint={provenance['progressFingerprint']}")

        mission["actionHistory"].append({
            "actionType": "SUPERVISE_ATTEMPT",
            "missionId": mission["missionId"],
            "workUnitId": wu["workUnitId"],
            "timestamp": _clock_value(clock),
            "actor": executor_name,
            "previousState": WORK_UNIT_STATUS["RUNNING"],
            "newState": decision,
            "reason": "; ".join(details),
        })

        for replan in replans_by_attempt.get(attempt.get("attempt"), []):
            changed = nullish(replan.get("changedFields"), [])
            mission["actionHistory"].append({
                "actionType": "SUPERVISE_REPLAN",
                "missionId": mission["missionId"],
                "workUnitId": wu["workUnitId"],
                "timestamp": _clock_value(clock),
                "actor": executor_name,
                "previousState": WORK_UNIT_STATUS["RUNNING"],
                "newState": "REPLAN_APPLIED",
                "reason": "; ".join([
                    f"replan={js_string(replan.get('replanNumber'))}",
                    f"afterAttempt={js_string(replan.get('afterAttempt'))}",
                    f"changedFields={','.join(js_string(c) for c in changed)}",
                ]),
            })
