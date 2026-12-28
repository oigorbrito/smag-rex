"""Git baseline capture, canonical semantics from smag-governance/src/git.mjs (getGitBaseline).

Fingerprint = sha256(HEAD, porcelain status, tracked files, content digest of every changed path).

The first three components are the source's. The content digest is the fix recorded in
docs/audits/git-baseline-audit.md and applied by decision: the source names a changed path but
not its content, so a further edit to an already-dirty path was not detected. Each path reported
by status (including both sides of a rename) contributes its current state: file content and
execute bit, symlink target, or "missing". Ignored paths never appear in status, so they stay out.
"""

from __future__ import annotations

import hashlib
import os
import stat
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


def status_paths(status: str) -> list:
    """Every path named by porcelain -z output, including the origin side of renames and copies."""
    tokens = status.split("\0")
    paths = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if len(token) < 4:
            i += 1
            continue
        xy = token[:2]
        paths.append(token[3:])
        if "R" in xy or "C" in xy:
            if i + 1 < len(tokens) and tokens[i + 1]:
                paths.append(tokens[i + 1])
            i += 2
        else:
            i += 1
    return sorted(set(paths))


def _content_digest(root: str, relative: str) -> str:
    """One lstat per path. Symlinks are not followed; a missing path is "X"."""
    full = os.path.join(root, relative)
    try:
        info = os.lstat(full)
    except FileNotFoundError:
        return "X"
    mode = info.st_mode
    if stat.S_ISLNK(mode):
        return "L " + hashlib.sha256(os.readlink(full).encode("utf-8", errors="surrogateescape")).hexdigest()
    if stat.S_ISREG(mode):
        executable = 1 if mode & stat.S_IXUSR else 0
        with open(full, "rb") as handle:
            return f"F {hashlib.sha256(handle.read()).hexdigest()} {executable}"
    if stat.S_ISDIR(mode):
        return "D"
    return "X"


def content_digest(root: str, status: str) -> str:
    lines = [f"{path}\t{_content_digest(root, path)}" for path in status_paths(status)]
    return hashlib.sha256("\n".join(lines).encode("utf-8", errors="surrogateescape")).hexdigest()


def get_git_baseline(root: Any) -> dict:
    root = str(root)
    head = _run_git_text(root, ["rev-parse", "HEAD"])
    status = _run_git_text(root, ["status", "--porcelain=v1", "-z", "--untracked-files=all", "."])
    tracked = _run_git_text(root, ["ls-files", "-z", "."])
    digest = content_digest(root, status)
    payload = "\0".join([head, status, tracked, digest]).encode("utf-8", errors="surrogateescape")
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
