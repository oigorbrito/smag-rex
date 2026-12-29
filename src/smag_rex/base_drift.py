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

import errno
import hashlib
import os
import stat as stat_mod
from pathlib import Path
from typing import Any, Mapping, Optional

from .path_policy import is_ignored_path


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FilesystemFaultError(Exception):
    """An injected filesystem fault (supervise.mjs ``faultInjection.filesystem``). Carries the fields the supervisor reads."""

    def __init__(self, message: str, code: str, path: str, classification: str):
        super().__init__(message)
        self.code = code
        self.path = path
        self.classification = classification


def capture_filesystem_baseline(root: Any, policy: Optional[Mapping[str, Any]] = None, faults: Any = None) -> dict:
    """``faults`` follows supervise.mjs: a list of {path, operation, reason?, code?, classification?} dicts.
    Without faults the result is unchanged from the previous behaviour (ADR-0002/0003)."""
    root_path = Path(root)
    policy = policy or {}
    faults = faults if isinstance(faults, list) else []
    entries: list = []
    ignored: list = []
    _walk(root_path, root_path, entries, policy, ignored, faults)
    fingerprint = _sha256("\n".join(entries).encode("utf-8"))
    return {
        "head": None,
        "status": None,
        "fingerprint": fingerprint,
        "partialObservation": len(ignored) > 0,
        "ignoredPaths": [o["path"] for o in ignored],
        "ignoredObservations": ignored,
    }


def _find_fault(relative: str, operation: str, faults: list) -> Optional[dict]:
    for fault in faults:
        if not isinstance(fault, dict):
            continue
        if fault.get("path") != relative:
            continue
        if fault.get("operation") != operation and fault.get("operation") != "any":
            continue
        return fault
    return None


def _fault_error(fault: dict, relative: str, operation: str) -> FilesystemFaultError:
    message = fault.get("reason")
    if message is None:
        message = f"Injected filesystem fault during {operation} for {relative}"
    code = fault.get("code")
    classification = fault.get("classification")
    return FilesystemFaultError(
        message,
        "EACCES" if code is None else code,
        relative,
        "required" if classification is None else classification,
    )


def _walk(root: Path, current: Path, entries: list, policy: Mapping[str, Any], ignored: list, faults: list) -> None:
    children = sorted(current.iterdir(), key=lambda p: p.name)
    for child in children:
        if child.name == ".git":
            continue
        relative = child.relative_to(root).as_posix()
        is_link = child.is_symlink()
        is_dir = (not is_link) and child.is_dir()

        if is_ignored_path(relative, policy):
            ignored.append(_observe_ignored(relative, child, is_dir, is_link, faults))
            continue

        if is_dir:
            fault = _find_fault(relative, "readdir", faults)
            if fault is not None:
                raise _fault_error(fault, relative, "readdir")
            entries.append(f"D {relative}")
            _walk(root, child, entries, policy, ignored, faults)
            continue
        if is_link:
            entries.append(f"L {relative} {os.readlink(child)}")
            continue
        info = child.stat()
        executable = 1 if info.st_mode & stat_mod.S_IXUSR else 0
        entries.append(f"F {relative} {info.st_size} {_sha256(child.read_bytes())} {executable}")


def _observe_ignored(relative: str, full: Path, is_dir: bool, is_link: bool, faults: list) -> dict:
    kind = "directory" if is_dir else ("symlink" if is_link else "file")
    try:
        if is_dir:
            fault = _find_fault(relative, "readdir", faults)
            if fault is not None:
                raise _fault_error(fault, relative, "readdir")
            list(full.iterdir())
        elif is_link:
            fault = _find_fault(relative, "readlink", faults)
            if fault is not None:
                raise _fault_error(fault, relative, "readlink")
            os.readlink(full)
        else:
            fault = _find_fault(relative, "readFile", faults)
            if fault is not None:
                raise _fault_error(fault, relative, "readFile")
            full.read_bytes()
        return {"path": relative, "kind": kind, "status": "IGNORED"}
    except Exception as error:  # noqa: BLE001 - the source records any observation error as IGNORED_ERROR
        return {
            "path": relative,
            "kind": kind,
            "status": "IGNORED_ERROR",
            "code": _error_code(error),
            "reason": str(error),
        }


def _error_code(error: BaseException) -> Optional[str]:
    """Node's error.code: a string such as EACCES. Python OSError carries an errno number, mapped to the same names."""
    if isinstance(error, FilesystemFaultError):
        return error.code
    number = getattr(error, "errno", None)
    if isinstance(number, int):
        return errno.errorcode.get(number)
    return None


def drifted(before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    """Same comparison the promotion gate performs: head and fingerprint must match."""
    return before.get("head") != after.get("head") or before.get("fingerprint") != after.get("fingerprint")
