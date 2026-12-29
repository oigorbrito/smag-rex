"""Rebuild only the task payload of an authorised runtime (codex and opencode), and validate the transition.

Ported from smag-governance/src/runtime-rebuild.mjs. Only ``args`` and the ``SMAG_TASK`` environment value may change.
Every other field, including nested values, must be strictly equal before and after (JavaScript
``isDeepStrictEqual``: ``true`` is not ``1`` and ``1000`` is not ``"1000"``; ``strict_equal`` reproduces that).
"""

from __future__ import annotations

import copy
from typing import Any

from .js_undefined import UNDEFINED

SUPPORTED_EXECUTORS = ("codex", "opencode")
TASK_ENV_KEY = "SMAG_TASK"
_MUTABLE_RUNTIME_FIELDS = ("args", "env")


class RuntimeRebuildError(Exception):
    pass


def rebuild_runtime_task_payload(current_runtime: Any, planned_instructions: Any) -> dict:
    _validate_task_description(planned_instructions)
    _normalize_runtime(current_runtime, "currentRuntime")

    nxt = copy.deepcopy(current_runtime)
    nxt["args"] = _task_args(current_runtime["executorName"], planned_instructions)
    env = copy.deepcopy(current_runtime.get("env")) if current_runtime.get("env") is not None else {}
    env[TASK_ENV_KEY] = planned_instructions
    nxt["env"] = env

    validation = validate_runtime_task_payload_transition(current_runtime, nxt, planned_instructions)
    if validation["status"] != "PASS":
        raise RuntimeRebuildError(validation["reason"])
    return nxt


def validate_runtime_task_payload_transition(before: Any, after: Any, planned_instructions: Any) -> dict:
    try:
        _validate_task_description(planned_instructions)
        _normalize_runtime(before, "beforeRuntime")
        _normalize_runtime(after, "afterRuntime")
    except (TypeError, RuntimeRebuildError) as error:
        return {"status": "BLOCK", "reason": str(error)}

    if before["executorName"] != after.get("executorName"):
        return {"status": "BLOCK", "reason": "runtime rebuild changed executorName"}
    if before["command"] != after.get("command"):
        return {"status": "BLOCK", "reason": "runtime rebuild changed command"}

    expected_args = _task_args(before["executorName"], planned_instructions)
    if not strict_equal(after.get("args"), expected_args):
        return {"status": "BLOCK", "reason": "runtime rebuild args do not match trusted executor task mapping"}

    for key in sorted(set(before) | set(after)):
        if key in _MUTABLE_RUNTIME_FIELDS:
            continue
        if not strict_equal(before.get(key, _ABSENT), after.get(key, _ABSENT)):
            return {"status": "BLOCK", "reason": "runtime rebuild changed authority-bearing field: " + key}

    before_env = before.get("env") if before.get("env") is not None else {}
    after_env = after.get("env") if after.get("env") is not None else {}
    for key in sorted(set(before_env) | set(after_env)):
        if key == TASK_ENV_KEY:
            continue
        if not strict_equal(before_env.get(key, _ABSENT), after_env.get(key, _ABSENT)):
            return {"status": "BLOCK", "reason": "runtime rebuild changed environment authority outside " + TASK_ENV_KEY + ": " + key}
    if not strict_equal(after_env.get(TASK_ENV_KEY), planned_instructions):
        return {"status": "BLOCK", "reason": TASK_ENV_KEY + " must equal the validated plannedInstructions"}

    return {"status": "PASS", "changedFields": ["args", "env." + TASK_ENV_KEY], "executorName": before["executorName"]}


_ABSENT = object()


def strict_equal(a: Any, b: Any) -> bool:
    """Deep equality with JavaScript strict types: bool, int and float are distinct kinds; absent equals absent."""
    if a is _ABSENT or b is _ABSENT:
        return a is b
    if a is UNDEFINED or b is UNDEFINED:  # undefined === undefined; a missing key is not undefined
        return a is b
    if type(a) is bool or type(b) is bool:
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    if a is None or b is None:
        return a is b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(strict_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        keys = set(a) | set(b)
        return all(strict_equal(a.get(k, _ABSENT), b.get(k, _ABSENT)) for k in keys)
    return False


def _task_args(executor_name: Any, task: str) -> list:
    if executor_name == "codex":
        return ["exec", task]
    if executor_name == "opencode":
        return ["run", task]
    raise RuntimeRebuildError("runtime rebuild is not validated for executor: " + str(executor_name))


def _normalize_runtime(runtime: Any, label: str) -> None:
    if not isinstance(runtime, dict):
        raise TypeError(label + " must be an object")
    if not isinstance(runtime.get("executorName"), str) or runtime.get("executorName") not in SUPPORTED_EXECUTORS:
        raise RuntimeRebuildError(label + ".executorName must be codex or opencode for runtime rebuild")
    command = runtime.get("command")
    if not isinstance(command, str) or command.strip() == "":
        raise TypeError(label + ".command must be a non-empty string")
    args = runtime.get("args")
    if args is not None and (not isinstance(args, list) or any(not isinstance(item, str) for item in args)):
        raise TypeError(label + ".args must be an array of strings")
    env = runtime.get("env")
    if env is not None:
        if not isinstance(env, dict):
            raise TypeError(label + ".env must be an object")
        for key, value in env.items():
            if not key:
                raise TypeError(label + ".env keys must be non-empty strings")
            if value is not None and not isinstance(value, str):
                raise TypeError(label + ".env." + key + " must be a string when configured")


def _validate_task_description(task: Any) -> None:
    if not isinstance(task, str) or task.strip() == "":
        raise TypeError("plannedInstructions must be a non-empty string for runtime rebuild")
