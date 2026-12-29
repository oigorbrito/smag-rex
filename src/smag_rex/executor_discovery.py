"""Executor discovery: the Codex probe and the probe runner.

Ported from smag-governance/src/executor-discovery.mjs (the Codex entry only; the other probes depend on the mini-SWE
and SWE-agent runtime specs, which are ported separately).

Statuses: NOT_INSTALLED (binary not found or not executable), INSTALLED (found, version probe failed), READY.
Probes run a real command with a 5 s timeout. Windows shims run through cmd.exe, as in the source.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from typing import Any, Optional

from .mini_swe_command_broker import js_trim, js_truthy

PROBE_TIMEOUT_S = 5.0
_SEMVER = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.\-]+)?")


async def probe_codex(command: str, env: Optional[dict] = None) -> dict:
    return await probe_version_executor(command, "codex", env=env)


async def probe_external_executor(command: str, env: Optional[dict] = None) -> dict:
    """The OpenCode entry (and the generic external adapter): same version probe, its own reason text."""
    return await probe_version_executor(command, "external executor", env=env)


async def probe_version_executor(command: str, label: str, *, env: Optional[dict] = None) -> dict:
    result = run_probe(command, ["--version"], env=env)
    if not result["found"]:
        return {"status": "NOT_INSTALLED", "reason": label + " not found"}
    version = js_trim(result["output"]) if result["output"] is not None else None
    if result["exitCode"] != 0:
        return {"status": "INSTALLED", "version": version, "reason": label + " returned non-zero"}
    return {"status": "READY", "version": version}


def run_probe(command: str, args: list, *, env: Optional[dict] = None, platform: Optional[str] = None) -> dict:
    platform = sys.platform if platform is None else platform
    invocation = build_probe_invocation(command, args, platform=platform, env=env if env is not None else os.environ)
    try:
        completed = subprocess.run(
            [invocation["file"], *invocation["args"]],
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_S,
            env=env,
        )
    except FileNotFoundError:
        return {"found": False, "exitCode": None, "output": None}
    except PermissionError:
        return {"found": False, "exitCode": None, "output": None}
    except subprocess.TimeoutExpired:
        return {"found": False, "exitCode": None, "output": None}
    stdout, stderr = completed.stdout or "", completed.stderr or ""
    if completed.returncode == 0:
        return {"found": True, "exitCode": 0, "output": stdout or stderr}
    return {"found": True, "exitCode": completed.returncode, "output": (stdout or stderr) or None}


def build_probe_invocation(command: str, args: list, *, platform: str, env: Any = None) -> dict:
    if platform != "win32":
        return {"file": command, "args": list(args)}
    env = env if env is not None else os.environ
    comspec = env.get("ComSpec") or env.get("COMSPEC") or "cmd.exe"
    return {"file": comspec, "args": ["/d", "/s", "/c", " ".join([command, *args])]}


def extract_semantic_version_line(output: Any) -> Optional[str]:
    text = "" if output is None else str(output)
    lines = [js_trim(line) for line in re.split(r"\r?\n", text)]
    lines = [line for line in lines if line]
    for line in reversed(lines):
        if _SEMVER.fullmatch(line):
            return line
    return None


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
