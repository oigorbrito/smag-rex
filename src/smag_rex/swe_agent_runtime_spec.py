"""SWE-agent runtime specification: pinned versions, the managed runtime layout and the Python selection rule.

Port of the donor's ``swe-agent-runtime-spec.mjs``. The managed runtime lives under ``.smag/runtime/swe-agent`` in the
repository root; the Python used for the entry point is, in order: ``SMAG_SWE_AGENT_PYTHON``, the managed venv if it
exists, then the system ``python3`` (``python`` on Windows).

The minimum-version check reproduces JavaScript's ``Number()`` on each dot-separated part: an empty part is 0, and
``" 3"`` is 3. A part that is not a plain decimal is NaN, which is never an integer, so the check fails.
"""

from __future__ import annotations

import math
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

SWE_AGENT_PACKAGE = "sweagent"
SWE_AGENT_PINNED_VERSION = "1.1.0"
SWE_AGENT_SOURCE_COMMIT = "0f3acafacabc0def8cc76b4e48acb4b6cf302cb9"
SWE_AGENT_SOURCE_URL = "https://github.com/SWE-agent/SWE-agent.git"
SWE_AGENT_RECOMMENDED_SWEREX_VERSION = "1.2.1"
SWE_AGENT_MIN_PYTHON = {"major": 3, "minor": 11}

# The donor derives its root from packages/smag-governance/src/.. /../..; this port's source is src/smag_rex/.
REPO_ROOT = Path(__file__).resolve().parents[2]
SWE_AGENT_RUNTIME_ROOT = REPO_ROOT / ".smag" / "runtime" / "swe-agent"
SWE_AGENT_VENV_ROOT = SWE_AGENT_RUNTIME_ROOT / "venv"
SWE_AGENT_SOURCE_ROOT = SWE_AGENT_RUNTIME_ROOT / "source"
SWE_AGENT_RUNTIME_MANIFEST = SWE_AGENT_RUNTIME_ROOT / "runtime-manifest.json"

_DECIMAL = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")


def swe_agent_managed_python(platform: Optional[str] = None) -> Path:
    platform = sys.platform if platform is None else platform
    if platform == "win32":
        return SWE_AGENT_VENV_ROOT / "Scripts" / "python.exe"
    return SWE_AGENT_VENV_ROOT / "bin" / "python"


def resolve_swe_agent_python(
    *,
    platform: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    exists: Optional[Callable[[str], bool]] = None,
    managed_python: Optional[str] = None,
) -> str:
    platform = sys.platform if platform is None else platform
    env = os.environ if env is None else env
    exists = os.path.exists if exists is None else exists
    override = env.get("SMAG_SWE_AGENT_PYTHON")
    if override:
        return override
    managed = str(managed_python) if managed_python is not None else str(swe_agent_managed_python(platform))
    if exists(managed):
        return managed
    return "python" if platform == "win32" else "python3"


def python_meets_swe_agent_minimum(version: Any) -> bool:
    text = "" if version is None else str(version)
    parts = [_js_number(part) for part in text.split(".")]
    major = parts[0] if len(parts) > 0 else math.nan
    minor = parts[1] if len(parts) > 1 else math.nan
    if not (_is_js_integer(major) and _is_js_integer(minor)):
        return False
    return major > SWE_AGENT_MIN_PYTHON["major"] or (
        major == SWE_AGENT_MIN_PYTHON["major"] and minor >= SWE_AGENT_MIN_PYTHON["minor"]
    )


def _js_number(text: str) -> float:
    """JavaScript Number(string) for the inputs the version check can see."""
    stripped = text.strip()
    if stripped == "":
        return 0.0
    if _DECIMAL.match(stripped):
        return float(stripped)
    return math.nan


def _is_js_integer(value: float) -> bool:
    return math.isfinite(value) and value == math.floor(value)
