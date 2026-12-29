"""mini-SWE runtime specification: pinned version, managed runtime layout and the Python selection rule.

Port of the donor's ``mini-swe-runtime-spec.mjs``. The managed runtime lives under ``.smag/runtime/mini-swe``; the
Python used for the bridge is, in order: ``SMAG_MINI_SWE_PYTHON``, the managed venv if it exists, then the system
``python3`` (``python`` on Windows). The minimum-version check reproduces JavaScript's ``Number()`` per part, as in
``swe_agent_runtime_spec``.
"""

from __future__ import annotations

import math
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

MINI_SWE_PACKAGE = "mini-swe-agent"
MINI_SWE_PINNED_VERSION = "2.4.6"
MINI_SWE_MIN_PYTHON = {"major": 3, "minor": 10}

REPO_ROOT = Path(__file__).resolve().parents[2]
MINI_SWE_RUNTIME_ROOT = REPO_ROOT / ".smag" / "runtime" / "mini-swe"
MINI_SWE_VENV_ROOT = MINI_SWE_RUNTIME_ROOT / "venv"
MINI_SWE_RUNTIME_MANIFEST = MINI_SWE_RUNTIME_ROOT / "runtime-manifest.json"

_DECIMAL = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")


def mini_swe_managed_python(platform: Optional[str] = None) -> Path:
    platform = sys.platform if platform is None else platform
    if platform == "win32":
        return MINI_SWE_VENV_ROOT / "Scripts" / "python.exe"
    return MINI_SWE_VENV_ROOT / "bin" / "python"


def resolve_mini_swe_python(
    *,
    platform: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    exists: Optional[Callable[[str], bool]] = None,
    managed_python: Optional[str] = None,
) -> str:
    platform = sys.platform if platform is None else platform
    env = os.environ if env is None else env
    exists = os.path.exists if exists is None else exists
    override = env.get("SMAG_MINI_SWE_PYTHON")
    if override:
        return override
    managed = str(managed_python) if managed_python is not None else str(mini_swe_managed_python(platform))
    if exists(managed):
        return managed
    return "python" if platform == "win32" else "python3"


def python_meets_mini_swe_minimum(version: Any) -> bool:
    text = "" if version is None else str(version)
    parts = [_js_number(part) for part in text.split(".")]
    major = parts[0] if len(parts) > 0 else math.nan
    minor = parts[1] if len(parts) > 1 else math.nan
    if not (_is_js_integer(major) and _is_js_integer(minor)):
        return False
    return major > MINI_SWE_MIN_PYTHON["major"] or (
        major == MINI_SWE_MIN_PYTHON["major"] and minor >= MINI_SWE_MIN_PYTHON["minor"]
    )


def _js_number(text: str) -> float:
    stripped = text.strip()
    if stripped == "":
        return 0.0
    if _DECIMAL.match(stripped):
        return float(stripped)
    return math.nan


def _is_js_integer(value: float) -> bool:
    return math.isfinite(value) and value == math.floor(value)
