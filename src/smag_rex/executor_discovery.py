"""Executor discovery: the probes, the discovery entry point, and resolve/select.

Ported from smag-governance/src/executor-discovery.mjs: discoverExecutors, the probes for Codex, OpenCode (the external
adapter), agy, mini-SWE, SWE-agent and smag-native, the version-line extractor, and resolveExecutor/selectExecutor.

Statuses: NOT_INSTALLED (not found, not executable, or not importable), INSTALLED (found, but not confirmed ready),
READY, BLOCKED (version mismatch or missing credentials). Discovery is explicit: no fallbacks, no inferred availability.

Differences from the donor, recorded in ADR-0041:
- Probes run one after another. The donor runs them in parallel. Results and their order are the same; latency is not.
- smag-native's command is sys.executable. The donor's is process.execPath, the Node binary.
- The donor resolves the mini-SWE and SWE-agent Python at module load. The port resolves them on each call, from the env
  it is given.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from typing import Any, Mapping, Optional

from .mini_swe_command_broker import js_trim, js_truthy
from .mini_swe_runtime_spec import MINI_SWE_PINNED_VERSION, resolve_mini_swe_python
from .swe_agent_runtime_spec import SWE_AGENT_PINNED_VERSION, resolve_swe_agent_python

PROBE_TIMEOUT_S = 5.0
_SEMVER = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.\-]+)?")
SMAG_NATIVE_VERSION = "smag-native 0.1.0"


def _nullish(*values: Any) -> Any:
    """JavaScript ``??`` chain: the first value that is not null or undefined. Empty strings and zero are kept."""
    for value in values:
        if value is not None:
            return value
    return None


def _env(env: Optional[Mapping[str, str]]) -> Mapping[str, str]:
    return os.environ if env is None else env


def _config_section(context: Any, key: str) -> dict:
    """``context.config?.<key>`` as a dict; anything that is not an object reads as absent."""
    ctx = context if isinstance(context, dict) else {}
    config = ctx.get("config")
    section = config.get(key) if isinstance(config, dict) else None
    return section if isinstance(section, dict) else {}


async def probe_version_executor(command: str, label: str, *, env: Optional[Mapping[str, str]] = None) -> dict:
    result = run_probe(command, ["--version"], env=env)
    if not result["found"]:
        return {"status": "NOT_INSTALLED", "reason": label + " not found"}
    version = js_trim(result["output"]) if result["output"] is not None else None
    if result["exitCode"] != 0:
        return {"status": "INSTALLED", "version": version, "reason": label + " returned non-zero"}
    return {"status": "READY", "version": version}


async def probe_codex(command: str, env: Optional[Mapping[str, str]] = None, context: Any = None) -> dict:
    return await probe_version_executor(command, "codex", env=env)


async def probe_external_executor(command: str, env: Optional[Mapping[str, str]] = None, context: Any = None) -> dict:
    """The OpenCode entry, and the generic external adapter: same version probe, its own reason text."""
    return await probe_version_executor(command, "external executor", env=env)


async def probe_agy(command: str, env: Optional[Mapping[str, str]] = None, context: Any = None) -> dict:
    return await probe_version_executor(command, "agy", env=env)


def run_python_probe(command: str, script: str, env: Mapping[str, str]) -> dict:
    """Run ``command -c script`` directly (no shell wrapper on Windows, as in the donor's execFile).

    Returns kind "ok" with stdout, "missing" for ENOENT/EACCES, or "failed" for a non-zero exit, a timeout or a signal.
    """
    try:
        completed = subprocess.run(
            [command, "-c", script], capture_output=True, text=True, timeout=PROBE_TIMEOUT_S, env=env
        )
    except (FileNotFoundError, PermissionError):
        return {"kind": "missing"}
    except (subprocess.TimeoutExpired, OSError):
        return {"kind": "failed"}
    if completed.returncode != 0:
        return {"kind": "failed"}
    return {"kind": "ok", "stdout": completed.stdout or ""}


async def _probe_python_package(
    command: str,
    *,
    context: Any,
    env: Mapping[str, str],
    config_key: str,
    label: str,
    module: str,
    package: str,
    pinned: str,
    expected_env: str,
    model_env: str,
    missing_reason: str,
    not_importable_reason: str,
    model_reason: str,
) -> dict:
    script = ";".join(
        ["import importlib.metadata as m", f"import {module}", f"print(m.version('{package}'))"]
    )
    result = run_python_probe(command, script, env)
    if result["kind"] == "missing":
        return {"status": "NOT_INSTALLED", "reason": missing_reason}
    if result["kind"] == "failed":
        return {"status": "NOT_INSTALLED", "version": None, "reason": not_importable_reason}
    version = extract_semantic_version_line(result["stdout"])
    section = _config_section(context, config_key)
    expected = _nullish(section.get("expectedVersion"), env.get(expected_env), pinned)
    if js_truthy(expected) and version != expected:
        found = version if version is not None else "unknown"
        return {
            "status": "BLOCKED",
            "version": version,
            "reason": f"{label} version mismatch: expected {expected}, found {found}",
        }
    model = _nullish(section.get("model"), env.get(model_env))
    if not js_truthy(model):
        return {"status": "INSTALLED", "version": version, "reason": model_reason}
    return {"status": "READY", "version": version}


async def probe_mini_swe(command: str, env: Optional[Mapping[str, str]] = None, context: Any = None) -> dict:
    return await _probe_python_package(
        command,
        context=context,
        env=_env(env),
        config_key="miniSwe",
        label="mini-swe",
        module="minisweagent",
        package="mini-swe-agent",
        pinned=MINI_SWE_PINNED_VERSION,
        expected_env="SMAG_MINI_SWE_EXPECTED_VERSION",
        model_env="SMAG_MINI_SWE_MODEL",
        missing_reason="python runtime for mini-SWE not found",
        not_importable_reason="mini-swe-agent Python package is not importable",
        model_reason="miniSwe.model or SMAG_MINI_SWE_MODEL is required",
    )


async def probe_swe_agent(command: str, env: Optional[Mapping[str, str]] = None, context: Any = None) -> dict:
    return await _probe_python_package(
        command,
        context=context,
        env=_env(env),
        config_key="sweAgent",
        label="SWE-agent",
        module="sweagent",
        package="sweagent",
        pinned=SWE_AGENT_PINNED_VERSION,
        expected_env="SMAG_SWE_AGENT_EXPECTED_VERSION",
        model_env="SMAG_SWE_AGENT_MODEL",
        missing_reason="python runtime for SWE-agent not found",
        not_importable_reason="SWE-agent Python package is not importable",
        model_reason="sweAgent.model or SMAG_SWE_AGENT_MODEL is required",
    )


async def probe_smag_native(command: Any = None, env: Optional[Mapping[str, str]] = None, context: Any = None) -> dict:
    env = _env(env)
    api_key = env.get("OPENAI_API_KEY") or env.get("SMAG_NATIVE_API_KEY")
    if not api_key:
        return {
            "status": "BLOCKED",
            "version": SMAG_NATIVE_VERSION,
            "reason": "OPENAI_API_KEY or SMAG_NATIVE_API_KEY is required",
        }
    return {"status": "READY", "version": SMAG_NATIVE_VERSION}


def extract_semantic_version_line(output: Any) -> Optional[str]:
    """The last line that is exactly a semantic version, after trimming; None if there is none."""
    text = "" if output is None else str(output)
    lines = [js_trim(line) for line in re.split(r"\r?\n", text)]
    lines = [line for line in lines if line]
    for line in reversed(lines):
        if _SEMVER.fullmatch(line):
            return line
    return None


def run_probe(
    command: str,
    args: list,
    *,
    env: Optional[Mapping[str, str]] = None,
    platform: Optional[str] = None,
) -> dict:
    """Donor runProbe: found/exitCode/output. Signal deaths have no numeric code in Node, so they read as not found."""
    platform = sys.platform if platform is None else platform
    invocation = build_probe_invocation(command, args, platform=platform, env=_env(env))
    try:
        completed = subprocess.run(
            [invocation["file"], *invocation["args"]],
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_S,
            env=None if env is None else dict(env),
        )
    except (FileNotFoundError, PermissionError, subprocess.TimeoutExpired, OSError):
        return {"found": False, "exitCode": None, "output": None}
    if completed.returncode < 0:
        return {"found": False, "exitCode": None, "output": None}
    stdout, stderr = completed.stdout or "", completed.stderr or ""
    return {"found": True, "exitCode": completed.returncode, "output": stdout or stderr}


def build_probe_invocation(command: str, args: list, *, platform: str, env: Any = None) -> dict:
    if platform != "win32":
        return {"file": command, "args": list(args)}
    env = env if env is not None else os.environ
    comspec = env.get("ComSpec") or env.get("COMSPEC") or "cmd.exe"
    return {"file": comspec, "args": ["/d", "/s", "/c", " ".join([command, *args])]}


def known_executors(env: Mapping[str, str]) -> tuple:
    """Donor EXTERNAL_EXECUTORS and EXPERIMENTAL_EXECUTORS, in the donor's order."""
    external = [
        {"id": "codex", "name": "Codex CLI", "command": "codex", "probe": probe_codex},
        {"id": "opencode", "name": "External executor adapter", "command": "opencode", "probe": probe_external_executor},
        {"id": "agy", "name": "Agy", "command": "agy", "probe": probe_agy},
    ]
    experimental = [
        {"id": "smag-native", "name": "SMAG Native Executor", "command": sys.executable, "probe": probe_smag_native},
        {
            "id": "mini-swe",
            "name": "mini-SWE Embedded Executor",
            "command": resolve_mini_swe_python(env=env),
            "probe": probe_mini_swe,
        },
        {
            "id": "swe-agent",
            "name": "SWE-agent Governed Executor",
            "command": resolve_swe_agent_python(env=env),
            "probe": probe_swe_agent,
        },
    ]
    return external, experimental


async def discover_executors(options: Optional[Mapping[str, Any]] = None) -> list:
    """Donor discoverExecutors. ``only`` may be an empty list (matches nothing); a probe that raises becomes
    NOT_INSTALLED with the error message, as in the donor."""
    options = options or {}
    env = _env(options.get("env"))
    external, experimental = known_executors(env)
    only = set(options["only"]) if options.get("only") is not None else None
    pool = external + experimental if options.get("includeExperimental") is True else external
    candidates = [e for e in pool if e["id"] in only] if only is not None else pool
    overrides = options.get("probeOverrides") or {}
    context = options.get("context") if options.get("context") is not None else {}

    results = []
    for executor in candidates:
        probe = overrides[executor["id"]] if overrides.get(executor["id"]) is not None else executor["probe"]
        try:
            outcome = await probe(executor["command"], env=env, context=context)
            results.append(
                {
                    "id": executor["id"],
                    "name": executor["name"],
                    "command": executor["command"],
                    "status": outcome["status"],
                    "version": outcome.get("version"),
                    "reason": outcome.get("reason"),
                }
            )
        except Exception as error:  # the donor maps any probe failure to NOT_INSTALLED with its message
            results.append(
                {
                    "id": executor["id"],
                    "name": executor["name"],
                    "command": executor["command"],
                    "status": "NOT_INSTALLED",
                    "version": None,
                    "reason": str(error),
                }
            )
    return results


def resolve_executor(executor_id: Any, discovered: Any) -> dict:
    """Donor resolveExecutor: the discovered entry for an id, which must be READY."""
    found = next((entry for entry in (discovered or []) if entry.get("id") == executor_id), None)
    if found is None:
        raise ValueError(f'executor "{executor_id}" is not a known executor')
    if found.get("status") != "READY":
        reason = found.get("reason")
        reason_text = reason if reason is not None else "not available"
        raise ValueError(f'executor "{executor_id}" is {found.get("status")}: {reason_text}')
    return found


def select_executor(preferred: Any, discovered: Any) -> dict:
    """Donor selectExecutor: the preferred executor if one is given, else the first READY executor."""
    if js_truthy(preferred):
        return resolve_executor(preferred, discovered)
    ready = next((entry for entry in (discovered or []) if entry.get("status") == "READY"), None)
    if ready is None:
        raise ValueError("no READY executor found")
    return ready
