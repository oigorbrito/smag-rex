"""Executor runtime builder and process adapter for the codex and opencode executors.

Ported from smag-governance/src/smag-core.mjs (``buildExecutorRuntime``, the ``codex`` and ``opencode`` cases) and from
``createProcessExecutorAdapter`` in executor-contract.mjs, with the default run through ``process_runner.run_process``.

Declared divergences and limits:

* Only ``codex`` and ``opencode`` are ported. The source's ``mini-swe``, ``swe-agent``, ``agy`` and the generic default
  case are not ported in this step; asking for them raises ``ValueError`` instead of building a runtime silently.
  ``smag-native`` stays unavailable, as in the source.
* JavaScript truthiness is kept: an empty task (``""``) and ``null`` both mean "no task". ``command`` uses ``??``
  semantics: only ``None`` falls back to the default command, so ``""`` is kept.
* ``executorVersion`` is omitted when the executor has no version (the source sets an ``undefined`` value, which
  ``JSON`` drops).
* The source's ``SMAG_MAX_TURNS`` is ``String(maxTurns)``; the port uses ``str`` on an integer, the same text for
  integers.
* The default run uses the source's minimal environment policy. Bare command names are not resolved through ``PATH``
  here; pass an absolute ``command`` or resolve it first (startup_readiness.resolve_executable).
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional

from .executor_contract import ProcessExecutorAdapter
from .process_runner import run_process

PORTED_EXECUTORS = ("codex", "opencode")
_TASK_VERB = {"codex": "exec", "opencode": "run"}
_DEFAULT_COMMAND = {"codex": "codex", "opencode": "opencode"}


def _truthy(value: Any) -> bool:
    """JavaScript truthiness for the values this builder receives (str, None, bool, numbers)."""
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return value != ""
    if isinstance(value, (int, float)):
        return value != 0 and value == value  # NaN is falsy in JavaScript
    return True


def build_executor_runtime(executor: Mapping[str, Any], task: Any, config: Optional[Mapping[str, Any]] = None) -> dict:
    """Build the runtime object for a codex or opencode executor, as ``buildExecutorRuntime`` does."""
    config = config or {}
    executor_id = executor.get("id")
    if executor_id not in PORTED_EXECUTORS:
        raise ValueError(f"executor {executor_id!r} is not ported in this step (ported: {', '.join(PORTED_EXECUTORS)})")

    env: dict = {}
    max_turns = config.get("maxTurns")
    if max_turns is not None:
        env["SMAG_MAX_TURNS"] = str(max_turns)
    if _truthy(task):
        env["SMAG_TASK"] = task

    runtime: dict = {"executorName": executor_id}
    if executor.get("version") is not None:
        runtime["executorVersion"] = executor["version"]
    runtime["command"] = executor["command"] if executor.get("command") is not None else _DEFAULT_COMMAND[executor_id]
    verb = _TASK_VERB[executor_id]
    runtime["args"] = [verb, task] if _truthy(task) else [verb]
    runtime["env"] = env
    return runtime


async def _default_run(payload: dict) -> dict:
    """Run one child process with the payload's command, args, cwd, env and timeout (the source's default run)."""
    return await run_process(
        payload["command"],
        payload.get("args") or [],
        cwd=payload.get("cwd"),
        env_mode=payload.get("envMode") or "minimal",
        env=payload.get("env"),
        env_allow=payload.get("envAllow"),
        timeout_ms=payload.get("timeoutMs") or 0,
        sensitive_env_keys=payload.get("sensitiveEnvKeys"),
        sensitive_values=payload.get("sensitiveValues"),
        signal=payload.get("signal"),
        on_event=payload.get("onEvent"),
    )


def build_process_executor_adapter(
    executor: Mapping[str, Any],
    runtime: Mapping[str, Any],
    run: Optional[Callable[[dict], Any]] = None,
) -> ProcessExecutorAdapter:
    """Wrap a built runtime in the executor contract adapter that ``supervise`` calls through ``execute``."""
    version = executor.get("version")
    identity = {
        "id": executor["id"],
        "name": executor.get("name"),
        "version": version if isinstance(version, str) and version.strip() else "unknown",
        "provider": None,
        "model": None,
    }
    return ProcessExecutorAdapter({"identity": identity, "runtime": dict(runtime), "run": run or _default_run})
