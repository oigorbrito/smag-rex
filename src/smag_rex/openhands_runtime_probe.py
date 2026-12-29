"""OpenHands runtime probes: package versions, runtime imports and the qualification manifest.

Ported from smag-governance/src/openhands-runtime-probe.mjs. The probes run the interpreter with ``-c`` and a fixed
code string, as the source does. Spawn failures are reported with the Node-style message ``spawnSync <cmd> <CODE>`` so
the recorded outcomes match.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Mapping, Optional

from .openhands_runtime_spec import OPENHANDS_PACKAGES, OPENHANDS_RUNTIME_IMPORTS, OPENHANDS_RUNTIME_MANIFEST

_DEFAULT_TIMEOUT_S = 30.0


class _SpawnResult:
    def __init__(self, status: Optional[int], stdout: str, stderr: str, error: Optional[str]) -> None:
        self.status = status
        self.stdout = stdout
        self.stderr = stderr
        self.error = error


def _spawn(command: str, code: str, timeout: float) -> _SpawnResult:
    try:
        completed = subprocess.run(
            [command, "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
        )
        return _SpawnResult(completed.returncode, completed.stdout, completed.stderr, None)
    except FileNotFoundError:
        return _SpawnResult(None, "", "", f"spawnSync {command} ENOENT")
    except PermissionError:
        return _SpawnResult(None, "", "", f"spawnSync {command} EACCES")
    except subprocess.TimeoutExpired:
        return _SpawnResult(None, "", "", f"spawnSync {command} ETIMEDOUT")


def _json_stringify(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def probe_openhands_packages(command: str, *, timeout: float = _DEFAULT_TIMEOUT_S) -> dict:
    code = "\n".join([
        "import importlib.metadata as m, json",
        "names=" + _json_stringify(list(OPENHANDS_PACKAGES.keys())),
        "print(json.dumps({n:m.version(n) for n in names}))",
    ])
    # The source joins these lines with ';'.
    code = ";".join(code.split("\n"))
    result = _spawn(command, code, timeout)
    expected = dict(OPENHANDS_PACKAGES)
    if result.error or result.status != 0:
        reason = result.error or (result.stderr.strip() if result.stderr.strip() else "OpenHands package probe failed")
        return {"ok": False, "versionsMatch": None, "expected": expected, "installed": None, "reason": reason}
    try:
        installed = json.loads(result.stdout.strip())
    except ValueError:
        return {"ok": False, "versionsMatch": None, "expected": expected, "installed": None,
                "reason": "OpenHands package probe returned invalid JSON"}
    matches = all(installed.get(name) == version for name, version in OPENHANDS_PACKAGES.items())
    return {
        "ok": matches,
        "versionsMatch": matches,
        "expected": expected,
        "installed": installed,
        "reason": None if matches else "OpenHands package version mismatch",
    }


def probe_openhands_runtime_imports(command: str, *, timeout: float = _DEFAULT_TIMEOUT_S) -> dict:
    code = "\n".join([
        "import importlib, json",
        "names=" + _json_stringify(list(OPENHANDS_RUNTIME_IMPORTS)),
        "errors={}",
        "for n in names:\n try:\n  importlib.import_module(n)\n except Exception as e:\n  errors[n]=type(e).__name__ + ': ' + str(e)",
        "print(json.dumps({'ok': not errors, 'errors': errors}))",
    ])
    result = _spawn(command, code, timeout)
    imports = list(OPENHANDS_RUNTIME_IMPORTS)
    if result.error or result.status != 0:
        message = result.error or (result.stderr.strip() if result.stderr.strip() else "OpenHands runtime import probe failed")
        return {"ok": False, "imports": imports, "errors": {"probe": message}}
    try:
        parsed = json.loads(result.stdout.strip())
    except ValueError:
        return {"ok": False, "imports": imports, "errors": {"probe": "invalid OpenHands runtime import probe output"}}
    errors = parsed.get("errors") if isinstance(parsed.get("errors"), dict) else {}
    return {"ok": parsed.get("ok") is True, "imports": imports, "errors": errors}


def assert_openhands_runtime_ready(command: str, *, timeout: float = _DEFAULT_TIMEOUT_S) -> dict:
    packages = probe_openhands_packages(command, timeout=timeout)
    if not packages["ok"]:
        installed = packages.get("installed")
        # Truthiness follows the source: null is omitted, an empty object is still printed.
        suffix = ": " + _json_stringify(installed) if installed is not None else ""
        raise RuntimeError(packages["reason"] + suffix)
    imports = probe_openhands_runtime_imports(command, timeout=timeout)
    if not imports["ok"]:
        raise RuntimeError("OpenHands runtime import probe failed: " + _json_stringify(imports["errors"]))
    return {"packages": packages, "imports": imports}


_FINGERPRINT = re.compile(r"^[a-f0-9]{64}$", re.IGNORECASE)


def inspect_openhands_runtime_manifest(
    *,
    manifest_path: Optional[Path] = None,
    installed: Optional[Mapping[str, str]] = None,
) -> dict:
    path = Path(manifest_path) if manifest_path is not None else OPENHANDS_RUNTIME_MANIFEST
    if not path.exists():
        return {"ok": False, "status": "MISSING", "manifestPath": str(path),
                "reason": "OpenHands runtime manifest is missing", "manifest": None}
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {"ok": False, "status": "INVALID", "manifestPath": str(path),
                "reason": "OpenHands runtime manifest is invalid JSON", "manifest": None}
    if not isinstance(manifest, dict):
        manifest = {}

    dependencies = manifest.get("dependencies") if isinstance(manifest.get("dependencies"), dict) else {}
    fingerprint = dependencies.get("freezeSha256")
    fingerprint_valid = isinstance(fingerprint, str) and bool(_FINGERPRINT.match(fingerprint))
    packages = manifest.get("packages") if isinstance(manifest.get("packages"), dict) else None
    packages_match_pin = packages is not None and all(
        packages.get(name) == version for name, version in OPENHANDS_PACKAGES.items())
    if installed is None:
        packages_match_installed = True
    else:
        packages_match_installed = packages is not None and all(
            packages.get(name) == installed.get(name) for name in OPENHANDS_PACKAGES)
    runtime_imports = manifest.get("runtimeImports")
    imports_ready = isinstance(runtime_imports, dict) and runtime_imports.get("ok") is True

    ok = fingerprint_valid and packages_match_pin and packages_match_installed and imports_ready
    python = manifest.get("python") if isinstance(manifest.get("python"), dict) else {}
    package_list = dependencies.get("packages")
    return {
        "ok": ok,
        "status": "CURRENT" if ok else "STALE",
        "manifestPath": str(path),
        "reason": None if ok else "OpenHands runtime manifest does not match the qualified runtime",
        "manifest": {
            "schemaVersion": manifest.get("schemaVersion"),
            "purpose": manifest.get("purpose"),
            "pythonVersion": python.get("version"),
            "packages": packages,
            "runtimeImports": runtime_imports,
            "dependencyFreezeSha256": fingerprint.lower() if fingerprint_valid else None,
            "packageCount": len(package_list) if isinstance(package_list, list) else None,
        },
    }
