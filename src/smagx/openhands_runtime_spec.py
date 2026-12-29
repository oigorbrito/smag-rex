"""OpenHands runtime pins and interpreter resolution.

Ported from smag-governance/src/openhands-runtime-spec.mjs. Pure functions; the managed-venv paths are computed from
this repository's layout, as in the source.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

OPENHANDS_PACKAGES: Mapping[str, str] = {
    "openhands-sdk": "1.49.2",
    "openhands-tools": "1.49.2",
    "openhands-workspace": "1.49.2",
    "openhands-agent-server": "1.49.2",
}
OPENHANDS_RUNTIME_IMPORTS: tuple = ("libtmux", "openhands.tools", "openhands.workspace", "openhands.agent_server.api")
OPENHANDS_MIN_PYTHON = (3, 12)

_MODULE_DIR = Path(__file__).resolve().parent
OPENHANDS_GOVERNANCE_ROOT = _MODULE_DIR.parent
OPENHANDS_REPO_ROOT = _MODULE_DIR.parents[1]
OPENHANDS_RUNTIME_ROOT = OPENHANDS_REPO_ROOT / ".smag" / "runtime" / "openhands-qualification"
OPENHANDS_VENV_ROOT = OPENHANDS_RUNTIME_ROOT / "venv"
OPENHANDS_RUNTIME_MANIFEST = OPENHANDS_RUNTIME_ROOT / "runtime-manifest.json"


def openhands_managed_python(platform: str = sys.platform) -> Path:
    if platform == "win32":
        return OPENHANDS_VENV_ROOT / "Scripts" / "python.exe"
    return OPENHANDS_VENV_ROOT / "bin" / "python"


def resolve_openhands_python(
    *,
    platform: str = sys.platform,
    env: Optional[Mapping[str, str]] = None,
    managed_python: Optional[Path] = None,
    exists: Optional[Callable[[Path], bool]] = None,
) -> str:
    env = os.environ if env is None else env
    exists = exists or (lambda p: Path(p).exists())
    override = env.get("SMAG_OPENHANDS_PYTHON")
    if override:
        return override
    managed = managed_python if managed_python is not None else openhands_managed_python(platform)
    if exists(managed):
        return str(managed)
    return "python" if platform == "win32" else "python3"


def _js_number(text: str) -> float:
    """Number(text) for the parts produced by String.split('.')."""
    if text.strip() == "":
        return 0.0
    try:
        return float(text)
    except ValueError:
        return float("nan")


def python_meets_openhands_minimum(version: Any) -> bool:
    text = "" if version is None else str(version)
    parts = text.split(".")
    major = _js_number(parts[0]) if len(parts) > 0 else float("nan")
    minor = _js_number(parts[1]) if len(parts) > 1 else float("nan")
    if not (_is_integer(major) and _is_integer(minor)):
        return False
    return major > OPENHANDS_MIN_PYTHON[0] or (major == OPENHANDS_MIN_PYTHON[0] and minor >= OPENHANDS_MIN_PYTHON[1])


def _is_integer(value: float) -> bool:
    return value == value and value not in (float("inf"), float("-inf")) and value.is_integer()
