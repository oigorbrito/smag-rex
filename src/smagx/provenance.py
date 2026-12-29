"""Execution provenance, ported from smag-governance/src/provenance.mjs (ADR-0024).

Parity surface (replayed against JavaScript fixtures):
* ``hash_structured``: SHA-256 of a canonical string that reproduces JavaScript's ``JSON.stringify`` for each value
  and the source's ``stableStringify`` quirks (``undefined`` as an object member becomes the text ``undefined``; an
  array member ``undefined`` becomes an empty string; ``NaN``/``Infinity`` become ``null``; ``-0`` becomes ``0``).
  Keys are sorted by UTF-16 code units. Strings are hashed as UTF-8 with lone surrogates replaced by U+FFFD, as Node
  does. ``hashStructured(undefined)`` raises.
* ``sanitize_acceptance``, ``sanitize_runtime_policy``, ``command_identity`` and the optional-string helpers.
* ``create_execution_provenance``: composition of the fields. The environment probes (commit, git and npm versions,
  platform, release, architecture, runtime version, profile) are injected through ``probes``; the real probes are in
  ``probe_*`` and are tested separately against this machine.

Declared divergences (ADR-0024):
* D-PROV-1: the harness source hash covers this package's Python sources and ``pyproject.toml``, not the JavaScript
  files. The algorithm is the same; the hashed bytes differ by design.
* D-PROV-2: ``environment.nodeVersion`` becomes ``environment.runtimeVersion`` and carries the Python version;
  ``arch`` uses ``platform.machine()`` (for example ``x86_64`` where Node reports ``x64``).
"""

from __future__ import annotations

import hashlib
import math
import os
import platform
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from .mini_swe_command_broker import js_trim
from .no_progress import js_number_string

NOT_CONFIGURED = "NOT_CONFIGURED"
EVIDENCE_SCHEMA_VERSION = 1


class _Undefined:
    """JavaScript ``undefined``: a missing member or an absent array element."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "UNDEFINED"


UNDEFINED = _Undefined()


def _js_units(value: str) -> str:
    """Combine adjacent surrogate code points into one code point, as JavaScript string pairs are."""
    if not any("\ud800" <= ch <= "\udfff" for ch in value):
        return value
    out: list = []
    i = 0
    while i < len(value):
        ch = value[i]
        if "\ud800" <= ch <= "\udbff" and i + 1 < len(value) and "\udc00" <= value[i + 1] <= "\udfff":
            code = 0x10000 + ((ord(ch) - 0xD800) << 10) + (ord(value[i + 1]) - 0xDC00)
            out.append(chr(code))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def js_json_string(value: str) -> str:
    """ECMAScript ``JSON.stringify`` for a string."""
    out = ['"']
    for ch in _js_units(value):
        code = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 0x20 or 0xD800 <= code <= 0xDFFF:
            out.append("\\u%04x" % code)
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _utf16_key(key: str) -> bytes:
    return key.encode("utf-16-be", "surrogatepass")


def _js_number_to_string(value: Any) -> str:
    """ECMAScript ``JSON.stringify`` for a number: non-finite becomes ``null``, ``-0`` becomes ``0``."""
    if isinstance(value, bool):
        raise TypeError("booleans are not numbers")
    number = float(value) if isinstance(value, int) and abs(value) > 2**53 else value
    if isinstance(number, float):
        if not math.isfinite(number):
            return "null"
        if number == 0:
            return "0"
        if isinstance(value, int) and abs(value) <= 2**53:
            return str(value)
        return js_number_string(number)
    return str(number)


def _stable_stringify(value: Any) -> Optional[str]:
    """The source's ``stableStringify``. Returns ``None`` where JavaScript returns ``undefined``."""
    if value is None:
        return "null"
    if value is UNDEFINED:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return js_json_string(value)
    if isinstance(value, (int, float)):
        return _js_number_to_string(value)
    if isinstance(value, list):
        parts = []
        for item in value:
            text = _stable_stringify(item)
            parts.append("" if text is None else text)  # Array.prototype.join renders undefined as ""
        return "[" + ",".join(parts) + "]"
    if isinstance(value, dict):
        members = []
        for key in sorted(value.keys(), key=_utf16_key):
            text = _stable_stringify(value[key])
            members.append(js_json_string(key) + ":" + ("undefined" if text is None else text))
        return "{" + ",".join(members) + "}"
    raise TypeError("unsupported value for stable stringify: " + type(value).__name__)


def _to_utf8_bytes(text: str) -> bytes:
    """Node encodes lone surrogates as U+FFFD when hashing a string."""
    fixed = _js_units(text)
    fixed = "".join("\ufffd" if "\ud800" <= ch <= "\udfff" else ch for ch in fixed)
    return fixed.encode("utf-8")


def hash_structured(value: Any) -> str:
    text = _stable_stringify(value)
    if text is None:
        raise TypeError('The "data" argument must be of type string, received undefined')
    return hashlib.sha256(_to_utf8_bytes(text)).hexdigest()


def _is_object(value: Any) -> bool:
    """JavaScript ``typeof value === "object"`` for values that can be non-null."""
    return isinstance(value, (dict, list))


def _is_truthy_object(value: Any) -> bool:
    return value is not None and value is not UNDEFINED and _is_object(value)


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        return obj[key] if key in obj else UNDEFINED
    return UNDEFINED


def _js_keys(value: Any) -> list:
    if isinstance(value, dict):
        return list(value.keys())
    if isinstance(value, list):
        return [str(i) for i in range(len(value))]
    return []


def _nullish(value: Any, default: Any) -> Any:
    return default if value is None or value is UNDEFINED else value


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _basename(path: str) -> str:
    """Node ``path.posix.basename`` for a non-empty string."""
    stripped = path.rstrip("/")
    if stripped == "":
        return ""
    return stripped.rsplit("/", 1)[-1]


def normalize_optional_string(value: Any) -> str:
    if not isinstance(value, str):
        return NOT_CONFIGURED
    trimmed = js_trim(value)
    if not trimmed:
        return NOT_CONFIGURED
    return trimmed


def prefer_configured(primary: Any, fallback: Any) -> str:
    configured = normalize_optional_string(primary)
    if configured != NOT_CONFIGURED:
        return configured
    return normalize_optional_string(fallback)


def normalize_optional_hash(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value, flags=re.IGNORECASE):
        return NOT_CONFIGURED
    return value.lower()


def command_identity(command: Any) -> str:
    if not isinstance(command, str):
        return NOT_CONFIGURED
    trimmed = js_trim(command)
    if not trimmed:
        return NOT_CONFIGURED
    return _basename(trimmed).lower()


_ARG_SHAPE = re.compile(r"[A-Za-z0-9_.:/\\-]+")


def _utf16_length(value: str) -> int:
    return len(_js_units(value).encode("utf-16-le", "surrogatepass")) // 2


def _redact_argument_shape(value: Any) -> str:
    if isinstance(value, str):
        if len(value) == 0:
            return ""
        if _ARG_SHAPE.fullmatch(value) and _utf16_length(value) <= 120:
            return value
        return "<arg:%d>" % _utf16_length(value)
    if value is UNDEFINED:
        return "undefined"
    if value is None or _is_object(value):
        return "object"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    return "object"


def _sanitize_command_config(value: Any) -> Optional[dict]:
    if not _is_truthy_object(value):
        return None
    args = _get(value, "args")
    env = _get(value, "env")
    timeout = _get(value, "timeoutMs")
    return {
        "command": command_identity(_get(value, "command")),
        "args": [_redact_argument_shape(item) for item in args] if isinstance(args, list) else [],
        "timeoutMs": timeout if _is_finite_number(timeout) else None,
        "envMode": normalize_optional_string(_nullish(_get(value, "envMode"), "minimal")),
        "envKeys": sorted(_js_keys(env), key=_utf16_key) if _is_truthy_object(env) else [],
    }


def sanitize_acceptance(acceptance: Any) -> Optional[dict]:
    if not _is_truthy_object(acceptance):
        return None
    return {
        "staging": _sanitize_command_config(_get(acceptance, "staging")),
        "target": _sanitize_command_config(_get(acceptance, "target")),
    }


def _string_list_sorted(value: Any) -> list:
    if not isinstance(value, list):
        return []
    return sorted([item for item in value if isinstance(item, str)], key=_utf16_key)


def sanitize_runtime_policy(runtime: Any) -> Optional[dict]:
    if not _is_truthy_object(runtime):
        return None
    env = _get(runtime, "env")
    timeout = _get(runtime, "timeoutMs")
    model_config = _get(runtime, "modelConfig")
    return {
        "command": command_identity(_get(runtime, "command")),
        "timeoutMs": timeout if _is_finite_number(timeout) else None,
        "envMode": normalize_optional_string(_nullish(_get(runtime, "envMode"), "minimal")),
        "envKeys": sorted(_js_keys(env), key=_utf16_key) if _is_truthy_object(env) else [],
        "embeddedMode": normalize_optional_string(_get(runtime, "embeddedMode")),
        "allowedCommands": _string_list_sorted(_get(runtime, "allowedCommands")),
        "expectedExecutorVersion": normalize_optional_string(_get(runtime, "expectedExecutorVersion")),
        "providerEnvironmentKeys": _string_list_sorted(_get(runtime, "providerEnvironmentKeys")),
        "modelConfigHashSha256": hash_structured(model_config) if _is_truthy_object(model_config) else NOT_CONFIGURED,
    }


def create_execution_provenance(input_value: Any = None, probes: Optional[dict] = None) -> dict:
    """Compose the provenance record. ``probes`` supplies the environment values (see module docstring)."""
    input_value = {} if input_value is None else input_value
    probes = probes or {}
    package = probes.get("package") or {}
    provenance = _get(input_value, "provenance")
    runtime = _get(input_value, "runtime")
    policy = _get(input_value, "policy")
    acceptance = _get(input_value, "acceptance")

    def configured(name: str) -> Any:
        return _get(provenance, name) if _is_truthy_object(provenance) else UNDEFINED

    environment = {
        "profile": probes.get("profile", "LINUX_NATIVE"),
        "platform": probes["platform"],
        "osRelease": probes["osRelease"],
        "arch": probes["arch"],
        "runtimeVersion": probes["runtimeVersion"],
        "npmVersion": prefer_configured(configured("npmVersion"), probes.get("npmVersion")),
        "gitVersion": prefer_configured(configured("gitVersion"), probes.get("gitVersion")),
        "runtimeEnvironmentMode": normalize_optional_string(_nullish(_get(runtime, "envMode"), "minimal")),
    }
    environment["fingerprintSha256"] = hash_structured(environment)

    return {
        "schemaVersion": EVIDENCE_SCHEMA_VERSION,
        "harness": {
            "packageName": _nullish(package.get("name"), NOT_CONFIGURED),
            "packageVersion": _nullish(package.get("version"), NOT_CONFIGURED),
            "sourceHashSha256": probes["harnessSourceHash"],
            "commit": prefer_configured(configured("harnessCommit"), probes.get("commit")),
        },
        "executor": {
            "name": prefer_configured(_get(runtime, "executorName"), command_identity(_get(runtime, "command"))),
            "version": normalize_optional_string(_get(runtime, "executorVersion")),
        },
        "model": {
            "provider": normalize_optional_string(_get(runtime, "provider")),
            "name": normalize_optional_string(_get(runtime, "model")),
        },
        "environment": environment,
        "configuration": {
            "agentInstructionsHashSha256": probes["agentInstructionsHash"],
            "policyHashSha256": hash_structured(None if policy is UNDEFINED else policy),
            "acceptanceHashSha256": hash_structured(sanitize_acceptance(acceptance)),
            "runtimePolicyHashSha256": hash_structured(sanitize_runtime_policy(runtime)),
            "donorEnvironmentFingerprintSha256": normalize_optional_hash(_get(runtime, "donorEnvironmentFingerprintSha256")),
        },
    }


def hash_harness_sources(source_dir: str, manifest_path: str) -> str:
    """Hash the harness sources (``.py`` files, sorted) and the manifest, as the source does for ``.mjs``/``.py``."""
    names = sorted(name for name in os.listdir(source_dir) if name.endswith(".py"))
    digest = hashlib.sha256()
    for name in names:
        digest.update(name.encode("utf-8") + b"\x00")
        digest.update(Path(source_dir, name).read_bytes() + b"\x00")
    digest.update(b"pyproject.toml\x00")
    digest.update(Path(manifest_path).read_bytes())
    return digest.hexdigest()


def hash_file_if_present(filename: str) -> str:
    try:
        return hashlib.sha256(Path(filename).read_bytes()).hexdigest()
    except FileNotFoundError:
        return NOT_CONFIGURED


def probe_commit(package_dir: str) -> str:
    try:
        result = subprocess.run(["git", "-C", package_dir, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return NOT_CONFIGURED
    value = result.stdout.strip() if result.returncode == 0 else ""
    return value if re.fullmatch(r"[0-9a-fA-F]{40}", value) else NOT_CONFIGURED


def probe_version_line(argv: list) -> str:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return NOT_CONFIGURED
    if result.returncode != 0:
        return NOT_CONFIGURED
    return js_trim(result.stdout) or NOT_CONFIGURED


def environment_profile(env: Optional[dict] = None) -> str:
    env = os.environ if env is None else env
    if env.get("CI"):
        return "CI_RUNNER"
    if sys.platform == "win32":
        return "WINDOWS_NATIVE"
    if sys.platform == "linux":
        return "LINUX_NATIVE"
    return "NATIVE_OTHER"
