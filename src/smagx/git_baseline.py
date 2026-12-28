"""Git baseline capture, ported from smag-governance/src/git.mjs (getGitBaseline).

Fingerprint = sha256(HEAD + NUL + porcelain status + NUL + tracked files), exactly as the source.

Known limit, preserved and tested (not fixed here; see docs/audits/git-baseline-audit.md):
the status output names each changed path and its state but not its content.
If a path is already dirty when the baseline is taken, a further edit that keeps the
same state does not change the fingerprint, so it is not detected as drift.
"""

from __future__ import annotations

import hashlib
import subprocess
from typing import Any, Optional


def _run_git_text(root: str, args: list) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
    )
    if result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or f"git {' '.join(args)} failed"
        raise RuntimeError(message)
    return result.stdout


def get_git_baseline(root: Any) -> dict:
    root = str(root)
    head = _run_git_text(root, ["rev-parse", "HEAD"])
    status = _run_git_text(root, ["status", "--porcelain=v1", "-z", "--untracked-files=all", "."])
    tracked = _run_git_text(root, ["ls-files", "-z", "."])
    payload = "\0".join([head, status, tracked]).encode("utf-8", errors="surrogateescape")
    fingerprint = hashlib.sha256(payload).hexdigest()
    head_trimmed = head.strip()
    return {
        "head": head_trimmed or None,
        "status": status,
        "fingerprint": fingerprint,
    }


def git_baseline_drifted(before: dict, after: dict) -> bool:
    """Same comparison as the promotion gate: fingerprint, and head when present."""
    return before.get("fingerprint") != after.get("fingerprint") or before.get("head") != after.get("head")


def try_git_baseline(root: Any) -> tuple:
    """Return (baseline, error). Mirrors the source's behaviour of throwing on unborn repositories."""
    try:
        return get_git_baseline(root), None
    except RuntimeError as error:
        return None, str(error)
