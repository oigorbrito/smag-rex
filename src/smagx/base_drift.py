"""Base drift detection, canonical semantics taken from smag-governance/src/supervise.mjs.

Decision (confirmed): the promotion-gate implementation in supervise.mjs is canonical.

What is fingerprinted:
- directories ("D <path>"), symlinks ("L <path> <target>") and files
  ("F <path> <size> <sha256> <exec>"), walking from the root and skipping ``.git``.
  ``exec`` is 1 when the owner execute bit is set, else 0 (ADR-0003);
- entries are sorted by name at every level (divergence from the source, which
  uses the filesystem's readdir order, so the hash is deterministic);
- paths matched by the ignore policy are NOT fingerprinted and NOT walked
  (ignored directories are not descended), but each one is recorded as an
  observation and the baseline is flagged ``partialObservation``.

Only the execute bit is fingerprinted, matching what the Git baseline sees
(``git status`` reports a mode change only for that bit). Other permission
changes are not drift, matching Git. The full mode is deliberately not used:
umask differences would create false drift.
"""

from __future__ import annotations

import hashlib
import os
import stat as stat_mod
from pathlib import Path
from typing import Any, Mapping, Optional

from .path_policy import is_ignored_path


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def capture_filesystem_baseline(root: Any, policy: Optional[Mapping[str, Any]] = None) -> dict:
    root_path = Path(root)
    policy = policy or {}
    entries: list = []
    ignored: list = []
    _walk(root_path, root_path, entries, policy, ignored)
    fingerprint = _sha256("\n".join(entries).encode("utf-8"))
    return {
        "head": None,
        "status": None,
        "fingerprint": fingerprint,
        "partialObservation": len(ignored) > 0,
        "ignoredPaths": [o["path"] for o in ignored],
        "ignoredObservations": ignored,
    }


def _walk(root: Path, current: Path, entries: list, policy: Mapping[str, Any], ignored: list) -> None:
    children = sorted(current.iterdir(), key=lambda p: p.name)
    for child in children:
        if child.name == ".git":
            continue
        relative = child.relative_to(root).as_posix()
        is_link = child.is_symlink()
        is_dir = (not is_link) and child.is_dir()

        if is_ignored_path(relative, policy):
            ignored.append(_observe_ignored(relative, child, is_dir, is_link))
            continue

        if is_dir:
            entries.append(f"D {relative}")
            _walk(root, child, entries, policy, ignored)
            continue
        if is_link:
            entries.append(f"L {relative} {os.readlink(child)}")
            continue
        info = child.stat()
        executable = 1 if info.st_mode & stat_mod.S_IXUSR else 0
        entries.append(f"F {relative} {info.st_size} {_sha256(child.read_bytes())} {executable}")


def _observe_ignored(relative: str, full: Path, is_dir: bool, is_link: bool) -> dict:
    kind = "directory" if is_dir else ("symlink" if is_link else "file")
    try:
        if is_dir:
            list(full.iterdir())
        elif is_link:
            os.readlink(full)
        else:
            full.read_bytes()
        return {"path": relative, "kind": kind, "status": "IGNORED"}
    except OSError as error:
        return {
            "path": relative,
            "kind": kind,
            "status": "IGNORED_ERROR",
            "code": getattr(error, "errno", None) and str(error.errno),
            "reason": str(error),
        }


def drifted(before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    """Same comparison the promotion gate performs: head and fingerprint must match."""
    return before.get("head") != after.get("head") or before.get("fingerprint") != after.get("fingerprint")
