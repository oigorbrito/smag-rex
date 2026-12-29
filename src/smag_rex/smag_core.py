"""Operational executor selection, adapter assembly and exit codes (the non-CLI part of the donor's smag-core.mjs).

Port of ``resolveOperationalExecutorSelection``, ``buildOperationalExecutorAdapter``, ``exitCodeFor`` and the two
config sanitizers from ``smag-core.mjs``, plus the donor's ``resolveExecutor``/``selectExecutor`` from
``executor-discovery.mjs``. The donor's ``main()`` (the CLI, about 1300 lines) is not ported here; it stays a GAP.

Factories are injected with the donor's names and receive the donor's dict shape, so the assembly can be compared without
starting a process. The defaults wrap the ported adapters.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Mapping, Optional

from .executor_contract import ProcessExecutorAdapter
from .executor_discovery import select_executor
from .executor_routing import classify_executor_route, resolve_executor_route
from .mini_swe_adapter import create_governed_mini_swe_runtime_adapter
from .js_primitives import js_truthy
from .supervise import _default_run as _supervise_default_run
from .swe_agent_adapter import create_swe_agent_runtime_adapter, swe_agent_host_bridge
from .mini_swe_runtime_spec import MINI_SWE_PINNED_VERSION, MINI_SWE_RUNTIME_MANIFEST
from .swe_agent_runtime_spec import SWE_AGENT_PINNED_VERSION
from .js_primitives import nullish

EXIT_CODES = {
    "PASS": 0,
    "BLOCKED": 10,
    "PENDING_APPROVAL": 11,
    "RUNTIME_FAILED": 12,
    "FAILED_ACCEPTANCE": 13,
    "BASE_DRIFT": 14,
    "DOCTOR_FAIL": 15,
    "INTERNAL_FAILURE": 70,
}

_SECRET_KEY = re.compile(r"(?:api[_-]?key|token|secret|password|credential)", re.IGNORECASE)


def exit_code_for(final_decision: Any) -> int:
    if final_decision == "PASS":
        return EXIT_CODES["PASS"]
    if final_decision == "PENDING_APPROVAL":
        return EXIT_CODES["PENDING_APPROVAL"]
    if final_decision == "RUNTIME_FAILED":
        return EXIT_CODES["RUNTIME_FAILED"]
    if final_decision in ("FAILED_ACCEPTANCE", "UNSATISFIED"):
        return EXIT_CODES["FAILED_ACCEPTANCE"]
    if final_decision == "BLOCKED_BASE_DRIFT":
        return EXIT_CODES["BASE_DRIFT"]
    if final_decision in ("BLOCKED", "BLOCKED_DEPENDENCY"):
        return EXIT_CODES["BLOCKED"]
    return EXIT_CODES["INTERNAL_FAILURE"]


def resolve_operational_executor_selection(
    *,
    explicit_executor: Any = None,
    routing_metadata: Optional[Mapping[str, Any]] = None,
    discovered: Optional[list] = None,
) -> dict:
    discovered = discovered if discovered is not None else []
    route = classify_executor_route(routing_metadata if routing_metadata is not None else {},
                                    {"explicitExecutor": explicit_executor})
    if js_truthy(route.get("preferredExecutor")):
        resolved = resolve_executor_route(route, discovered)
        if not js_truthy(resolved.get("selectedExecutor")):
            status = resolved.get("unavailableStatus")
            reason = resolved.get("unavailableReason")
            message = (f'routed executor "{route["preferredExecutor"]}" is unavailable '
                       f'({status if status is not None else "UNKNOWN"})')
            if js_truthy(reason):
                message += f": {reason}"
            raise ValueError(message)
        return {"executor": select_executor(resolved["selectedExecutor"], discovered), "route": resolved}
    return {"executor": None, "route": route}


def build_operational_executor_adapter(
    executor: Mapping[str, Any],
    runtime: Mapping[str, Any],
    config: Optional[Mapping[str, Any]] = None,
    *,
    create_mini_adapter: Optional[Callable[[dict], Any]] = None,
    create_swe_adapter: Optional[Callable[[dict], Any]] = None,
    create_swe_bridge: Optional[Callable[[dict], Any]] = None,
    create_process_adapter: Optional[Callable[[dict], Any]] = None,
) -> Any:
    config = config if config is not None else {}
    if executor.get("id") == "smag-native":
        raise ValueError('executor "smag-native" is experimental-only and unavailable in the SMAG product runtime')

    mini_factory = create_mini_adapter or _default_mini_adapter
    swe_factory = create_swe_adapter or _default_swe_adapter
    bridge_factory = create_swe_bridge or swe_agent_host_bridge
    process_factory = create_process_adapter or _default_process_adapter

    if executor.get("id") == "mini-swe":
        mini = nullish(config.get("miniSwe"), {})
        return mini_factory({
            "version": nullish(executor.get("version"), "unknown"),
            "provider": nullish(mini.get("provider"), None),
            "model": nullish(mini.get("model"), os.environ.get("SMAG_MINI_SWE_MODEL")),
            "modelConfig": sanitize_mini_swe_model_config(nullish(mini.get("modelConfig"), {})),
            "providerEnvironmentKeys": sanitize_provider_environment_keys(nullish(mini.get("providerEnvironmentKeys"), [])),
            "python": nullish(mini.get("python"), executor.get("command")),
            "allowedCommands": nullish(mini.get("allowedCommands"), []),
            "commandTimeoutMs": nullish(mini.get("commandTimeoutMs"), 30000),
            "sensitiveEnvironmentKeys": nullish(mini.get("sensitiveEnvironmentKeys"), []),
        })

    if executor.get("id") == "swe-agent":
        swe = nullish(config.get("sweAgent"), {})
        model = nullish(runtime.get("model"), nullish(swe.get("model"), os.environ.get("SMAG_SWE_AGENT_MODEL")))
        version = nullish(executor.get("version"), SWE_AGENT_PINNED_VERSION)

        def create_bridge(_context: Any = None) -> Any:
            options = {
                "python": nullish(swe.get("python"), nullish(runtime.get("command"), executor.get("command"))),
                "version": version,
                "model": model,
                "apiBase": swe.get("apiBase"),
                "callLimit": swe.get("callLimit"),
                "processTimeoutMs": swe.get("processTimeoutMs"),
            }
            return bridge_factory(options)

        return swe_factory({
            "version": version,
            "provider": nullish(runtime.get("provider"), nullish(swe.get("provider"), "ollama")),
            "model": model,
            "createBridge": create_bridge,
        })

    version = executor.get("version")
    return process_factory({
        "identity": {
            "id": executor.get("id"),
            "name": executor.get("name"),
            "version": version if version is not None else "unknown",
            "provider": nullish(runtime.get("provider"), None),
            "model": nullish(runtime.get("model"), None),
        },
        "runtime": dict(runtime),
        "run": _supervise_default_run,
    })


def build_executor_runtime(
    executor: Mapping[str, Any],
    task: Any,
    config: Optional[Mapping[str, Any]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> dict:
    """Donor buildExecutorRuntime (smag-core.mjs). Covers every executor the donor covers, not only codex and opencode.

    ``env`` stands for ``process.env``. A key the donor leaves undefined is omitted (not None), as in JSON.
    """
    config = config if config is not None else {}
    env = os.environ if env is None else env
    env_overrides: dict = {}
    if config.get("maxTurns") is not None:
        env_overrides["SMAG_MAX_TURNS"] = _js_string(config["maxTurns"])
    if js_truthy(task):
        env_overrides["SMAG_TASK"] = task

    metadata: dict = {"executorName": executor.get("id")}
    if executor.get("version") is not None:
        metadata["executorVersion"] = executor["version"]

    executor_id = executor.get("id")
    if executor_id == "smag-native":
        raise ValueError('executor "smag-native" is experimental-only and unavailable in the SMAG product runtime')
    if executor_id == "mini-swe":
        mini = nullish(config.get("miniSwe"), {})
        model_config = sanitize_mini_swe_model_config(nullish(mini.get("modelConfig"), {}))
        provider_keys = sanitize_provider_environment_keys(nullish(mini.get("providerEnvironmentKeys"), []))
        return {
            **metadata,
            "provider": nullish(mini.get("provider"), None),
            "model": nullish(mini.get("model"), nullish(env.get("SMAG_MINI_SWE_MODEL"), None)),
            "command": nullish(mini.get("python"), nullish(executor.get("command"), _default_python())),
            "args": [],
            "env": env_overrides,
            "embeddedMode": "restricted",
            "allowedCommands": [],
            "expectedExecutorVersion": nullish(
                mini.get("expectedVersion"),
                nullish(env.get("SMAG_MINI_SWE_EXPECTED_VERSION"), MINI_SWE_PINNED_VERSION),
            ),
            "modelConfig": model_config,
            "providerEnvironmentKeys": provider_keys,
            "donorEnvironmentFingerprintSha256": read_mini_swe_dependency_fingerprint(),
        }
    if executor_id == "swe-agent":
        swe = nullish(config.get("sweAgent"), {})
        return {
            **metadata,
            "provider": nullish(swe.get("provider"), "ollama"),
            "model": nullish(swe.get("model"), nullish(env.get("SMAG_SWE_AGENT_MODEL"), None)),
            "command": nullish(swe.get("python"), nullish(executor.get("command"), _default_python())),
            "args": [],
            "env": env_overrides,
            "expectedExecutorVersion": nullish(
                swe.get("expectedVersion"),
                nullish(env.get("SMAG_SWE_AGENT_EXPECTED_VERSION"), SWE_AGENT_PINNED_VERSION),
            ),
        }
    if executor_id == "codex":
        return {
            **metadata,
            "command": nullish(executor.get("command"), "codex"),
            "args": ["exec", task] if js_truthy(task) else ["exec"],
            "env": env_overrides,
        }
    if executor_id == "opencode":
        return {
            **metadata,
            "command": nullish(executor.get("command"), "opencode"),
            "args": ["run", task] if js_truthy(task) else ["run"],
            "env": env_overrides,
        }
    if executor_id == "agy":
        return {
            **metadata,
            "command": nullish(executor.get("command"), "agy"),
            "args": ["--print", task, "--dangerously-skip-permissions"] if js_truthy(task) else [],
            "env": env_overrides,
        }
    runtime = {**metadata, "args": [task] if js_truthy(task) else [], "env": env_overrides}
    if executor.get("command") is not None:
        runtime["command"] = executor["command"]
    return runtime


def read_mini_swe_dependency_fingerprint() -> Optional[str]:
    """Donor readMiniSweDependencyFingerprint: the manifest's freezeSha256 if it is 64 hex digits, else None."""
    try:
        with open(MINI_SWE_RUNTIME_MANIFEST, encoding="utf-8") as handle:
            parsed = json.loads(handle.read())
    except (OSError, ValueError):
        return None
    dependencies = parsed.get("dependencies") if isinstance(parsed, dict) else None
    value = dependencies.get("freezeSha256") if isinstance(dependencies, dict) else None
    if isinstance(value, str) and re.fullmatch(r"[a-fA-F0-9]{64}", value):
        return value.lower()
    return None


def _default_python() -> str:
    import sys

    return "python" if sys.platform == "win32" else "python3"


def _js_string(value: Any) -> str:
    """JavaScript String() for the numbers and strings that reach the runtime env."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def sanitize_mini_swe_model_config(value: Any) -> dict:
    if not isinstance(value, dict):
        return {}  # donor: null, a primitive or an array gives {}
    clone = json.loads(json.dumps(value))
    _assert_no_secret_config(clone, [])
    return clone


def sanitize_provider_environment_keys(value: Any) -> list:
    if not isinstance(value, list) or any(not isinstance(k, str) or not k.strip() for k in value):
        raise ValueError("miniSwe.providerEnvironmentKeys must be an array of non-empty strings")
    return list(dict.fromkeys(value))


def _assert_no_secret_config(value: Any, path: list) -> None:
    if not isinstance(value, (dict, list)):
        return
    entries = value.items() if isinstance(value, dict) else enumerate(value)
    for key, child in entries:
        key_text = str(key)
        next_path = path + [key_text]
        if _SECRET_KEY.search(key_text):
            raise ValueError("miniSwe.modelConfig must not contain secrets: " + ".".join(next_path))
        _assert_no_secret_config(child, next_path)


def _default_mini_adapter(args: dict) -> Any:
    return create_governed_mini_swe_runtime_adapter(
        version=args["version"],
        provider=args["provider"],
        model=args["model"],
        model_config=args["modelConfig"],
        provider_environment_keys=args["providerEnvironmentKeys"],
        python=args["python"],
        allowed_commands=args["allowedCommands"],
        command_timeout_ms=args["commandTimeoutMs"],
        sensitive_environment_keys=args["sensitiveEnvironmentKeys"],
    )


def _default_swe_adapter(args: dict) -> Any:
    return create_swe_agent_runtime_adapter(
        create_bridge=args["createBridge"], version=args["version"], provider=args["provider"], model=args["model"]
    )


def _default_process_adapter(args: dict) -> ProcessExecutorAdapter:
    return ProcessExecutorAdapter({"identity": args["identity"], "runtime": args["runtime"],
                                   "run": args.get("run") or _supervise_default_run})
