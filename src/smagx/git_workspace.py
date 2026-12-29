"""Git workspace operations, ported from smag-governance/src/git.mjs (POSIX paths).

Covers: status and change listing, the per-staging baseline index (read-tree HEAD, add -f -A, diff against the index),
backup of a workspace as a bounded Git snapshot (local clone, detached checkout, tracked and untracked materialisation)
or as an exact tree copy, promotion of audited changes, restore, and the tree copy.

Port notes (ADR-0023):
* Git runs through ``process_runner.run_process`` with the same minimal environment policy as the source's ``runGit``.
* The module-level map of baseline indexes is kept as the source keeps it; ``list_changed_files`` consumes it once.
* The Windows branch of ``copyWorkspaceTree`` (filter, deferred dependency links, junctions) is NOT ported. It raises
  ``NotImplementedError`` on ``win32`` rather than silently taking the POSIX path.
* ``fs.cp`` with ``dereference: false`` and ``verbatimSymlinks: true`` is reproduced as ``shutil.copytree(symlinks=True)``
  and ``os.symlink`` of the verbatim target. Timestamps are not preserved (the source does not preserve them either).
"""

from __future__ import annotations

import hashlib  # noqa: F401  (kept for parity of imports in later ports)
import os
import shutil
import stat as _stat
import sys
import tempfile
from typing import Any, Optional

from .mini_swe_command_broker import js_trim
from .process_runner import run_process

_STAGING_BASELINE_INDEXES: dict = {}


async def run_git(cwd: str, args: list, *, env: Optional[dict] = None, timeout_ms: int = 0) -> dict:
    return await run_process("git", args, cwd=cwd, env=env, timeout_ms=timeout_ms)


async def _run_git_text(root: str, args: list) -> str:
    result = await run_git(root, args)
    if not result["ok"]:
        raise RuntimeError(_first_text(result["stderr"], result["stdout"]) or "git " + " ".join(args) + " failed")
    return result["stdout"]


async def _run_git_required(root: str, args: list, env: Optional[dict] = None) -> dict:
    result = await run_git(root, args, env=env)
    if not result["ok"]:
        raise RuntimeError(_first_text(result["stderr"], result["stdout"]) or "git " + " ".join(args) + " failed")
    return result


def _first_text(*values: str) -> str:
    """JavaScript ``a.trim() || b.trim()`` chain."""
    for value in values:
        trimmed = js_trim(value or "")
        if trimmed:
            return trimmed
    return ""


async def is_git_repo(root: str) -> bool:
    result = await run_git(root, ["rev-parse", "--is-inside-work-tree"])
    return bool(result["ok"])


async def list_changed_files(root: str) -> list:
    resolved_root = os.path.abspath(root)
    baseline = _STAGING_BASELINE_INDEXES.get(resolved_root)
    if baseline is not None:
        try:
            return await list_changed_files_against_baseline_index(resolved_root, baseline["indexPath"])
        finally:
            _STAGING_BASELINE_INDEXES.pop(resolved_root, None)
            shutil.rmtree(baseline["tempRoot"], ignore_errors=True)

    result = await run_git(root, ["status", "--porcelain=v1", "-z", "--untracked-files=all"])
    if not result["ok"]:
        raise RuntimeError(_first_text(result["stderr"], result["stdout"]) or "git status failed")
    return parse_porcelain_status_z(result["stdout"])


async def create_workspace_baseline_index(root: str, index_path: str) -> str:
    absolute = os.path.abspath(index_path)
    os.makedirs(os.path.dirname(absolute), exist_ok=True)
    if os.path.lexists(absolute):
        os.unlink(absolute)
    env = {"GIT_INDEX_FILE": absolute}
    await _run_git_required(root, ["read-tree", "HEAD"], env)
    # Captures the complete pre-executor staging state, as the source does.
    await _run_git_required(root, ["add", "-f", "-A", "--", "."], env)
    return absolute


async def list_changed_files_against_baseline_index(root: str, index_path: str) -> list:
    env = {"GIT_INDEX_FILE": os.path.abspath(index_path)}
    changed = await _run_git_required(root, ["diff", "--name-only", "-z", "--no-ext-diff", "--", "."], env)
    untracked = await _run_git_required(root, ["ls-files", "--others", "-z", "--", "."], env)
    result: list = []
    for entry in _split_nul(changed["stdout"]):
        normalized = normalize_git_path(entry)
        exists = _lexists_strict(os.path.join(root, normalized))
        result.append({
            "kind": "modified" if exists else "deleted",
            "status": " M" if exists else " D",
            "path": normalized,
        })
    for entry in _split_nul(untracked["stdout"]):
        result.append({"kind": "untracked", "status": "??", "path": normalize_git_path(entry)})
    return result


def parse_porcelain_status_z(output: str) -> list:
    records = [entry for entry in str(output).split("\x00") if entry]
    files: list = []
    index = 0
    while index < len(records):
        record = records[index]
        status = record[:2]
        raw_path = record[3:]
        kind = _classify_status(status)
        if kind == "renamed":
            index += 1
            new_path = records[index] if index < len(records) else ""
            files.append({
                "kind": "renamed",
                "status": status,
                "oldPath": normalize_git_path(raw_path),
                "newPath": normalize_git_path(new_path),
            })
        else:
            files.append({"kind": kind, "status": status, "path": normalize_git_path(raw_path)})
        index += 1
    return files


def build_local_clone_args(source: str, destination: str) -> list:
    return ["clone", "--quiet", "--no-checkout", "--local", "--no-hardlinks", source, destination]


def summarize_changes(changes: list) -> list:
    summary: list = []
    for change in changes:
        if change["kind"] == "renamed":
            summary.append({"kind": change["kind"], "oldPath": change["oldPath"], "newPath": change["newPath"]})
        else:
            summary.append({"kind": change["kind"], "path": change.get("path")})
    return summary


async def backup_directory(source: str, destination: str, *, platform: Optional[str] = None) -> None:
    resolved_source = os.path.abspath(source)
    resolved_destination = os.path.abspath(destination)
    _rm(resolved_destination)
    os.makedirs(os.path.dirname(resolved_destination), exist_ok=True)

    # Rollback backups (smag-backup-*) are exact copies; the bounded projection must not apply to them.
    if os.path.basename(resolved_destination).startswith("smag-backup-"):
        copy_workspace_tree(resolved_source, resolved_destination, platform=platform)
        return

    if await _is_git_repo_safe(resolved_source):
        await _create_git_workspace_snapshot(resolved_source, resolved_destination)
    else:
        copy_workspace_tree(resolved_source, resolved_destination, platform=platform)

    if await _is_git_repo_safe(resolved_destination):
        existing = _STAGING_BASELINE_INDEXES.get(resolved_destination)
        if existing is not None:
            shutil.rmtree(existing["tempRoot"], ignore_errors=True)
        temp_root = tempfile.mkdtemp(prefix="smag-baseline-index-", dir=os.path.dirname(resolved_destination))
        index_path = os.path.join(temp_root, "index")
        await create_workspace_baseline_index(resolved_destination, index_path)
        _STAGING_BASELINE_INDEXES[resolved_destination] = {"tempRoot": temp_root, "indexPath": index_path}


async def _is_git_repo_safe(root: str) -> bool:
    try:
        return await is_git_repo(root)
    except Exception:  # noqa: BLE001 - the source catches and returns false
        return False


async def _create_git_workspace_snapshot(source: str, destination: str) -> None:
    head = js_trim(await _run_git_text(source, ["rev-parse", "HEAD"]))
    if not head:
        raise RuntimeError("cannot stage Git workspace without HEAD")

    origin = await run_git(source, ["config", "--get", "remote.origin.url"])
    if not origin["ok"] and origin["code"] != 1:
        raise RuntimeError(_first_text(origin["stderr"], origin["stdout"]) or "git config remote.origin.url failed")
    origin_url = js_trim(origin["stdout"]) if origin["ok"] else None

    clone = await run_git(os.path.dirname(destination), build_local_clone_args(source, destination))
    if not clone["ok"]:
        raise RuntimeError(_first_text(clone["stderr"], clone["stdout"]) or "git local clone failed")

    if origin_url:
        await _run_git_required(destination, ["remote", "set-url", "origin", origin_url])
    else:
        await _run_git_required(destination, ["remote", "remove", "origin"])

    await _run_git_required(destination, ["checkout", "--quiet", "--detach", head])
    await _materialize_tracked_workspace(source, destination)

    untracked = await _run_git_required(source, ["ls-files", "--others", "--exclude-standard", "-z", "--", "."])
    for relative in _split_nul(untracked["stdout"]):
        _copy_workspace_path(source, destination, relative)


async def _materialize_tracked_workspace(source: str, destination: str) -> None:
    tracked = await _run_git_required(source, ["ls-files", "-z", "--", "."])
    changed = await _run_git_required(source, ["diff", "--name-only", "-z", "HEAD", "--", "."])
    paths = list(dict.fromkeys(_split_nul(tracked["stdout"]) + _split_nul(changed["stdout"])))
    for relative in paths:
        normalized = normalize_git_path(relative)
        source_path = os.path.join(source, normalized)
        destination_path = os.path.join(destination, normalized)
        if not _lexists_strict(source_path):
            _rm(destination_path)
            continue
        _rm(destination_path)
        _copy_workspace_path(source, destination, normalized)


def _copy_workspace_path(source_root: str, destination_root: str, relative: str) -> None:
    normalized = normalize_git_path(relative)
    source = os.path.join(source_root, normalized)
    destination = os.path.join(destination_root, normalized)
    info = os.lstat(source)
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    if _stat.S_ISLNK(info.st_mode):
        os.symlink(os.readlink(source), destination)
    elif _stat.S_ISDIR(info.st_mode):
        shutil.copytree(source, destination, symlinks=True, dirs_exist_ok=True)
    else:
        shutil.copyfile(source, destination)
        shutil.copymode(source, destination)


def restore_directory(source: str, destination: str) -> None:
    _rm(destination)
    shutil.copytree(source, destination, symlinks=True)


def apply_promotion(target_root: str, staging_root: str, changes: list) -> None:
    ordered = (
        [c for c in changes if c["kind"] == "deleted"]
        + [c for c in changes if c["kind"] == "renamed"]
        + [c for c in changes if c["kind"] in ("added", "modified", "untracked")]
    )
    for change in ordered:
        if change["kind"] == "deleted":
            _rm(os.path.join(target_root, change["path"]))
            continue
        if change["kind"] == "renamed":
            _rm(os.path.join(target_root, change["oldPath"]))
            source = os.path.join(staging_root, change["newPath"])
            destination = os.path.join(target_root, change["newPath"])
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            _cp(source, destination)
            continue
        source = os.path.join(staging_root, change["path"])
        destination = os.path.join(target_root, change["path"])
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        _cp(source, destination)


def copy_workspace_tree(source: str, destination: str, *, platform: Optional[str] = None) -> None:
    resolved_platform = platform if platform is not None else sys.platform
    if resolved_platform == "win32":
        raise NotImplementedError("Windows staging copy is not ported (ADR-0023)")
    shutil.copytree(source, destination, symlinks=True, dirs_exist_ok=True)


def normalize_git_path(value: str) -> str:
    return value.replace("\\", "/")


def _classify_status(status: str) -> str:
    if status == "??":
        return "untracked"
    if status[0:1] == "R" or status[1:2] == "R":
        return "renamed"
    if "D" in status:
        return "deleted"
    if "A" in status:
        return "added"
    if "M" in status:
        return "modified"
    if "C" in status:
        return "added"
    return "modified"


def _split_nul(output: str) -> list:
    return [entry for entry in str(output).split("\x00") if entry]


def _lexists_strict(path: str) -> bool:
    try:
        os.lstat(path)
        return True
    except FileNotFoundError:
        return False


def _rm(path: str) -> None:
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def _cp(source: str, destination: str) -> None:
    info = os.lstat(source)
    if os.path.lexists(destination) and not _stat.S_ISDIR(info.st_mode):
        _rm(destination)
    if _stat.S_ISLNK(info.st_mode):
        os.symlink(os.readlink(source), destination)
    elif _stat.S_ISDIR(info.st_mode):
        shutil.copytree(source, destination, symlinks=True, dirs_exist_ok=True)
    else:
        shutil.copyfile(source, destination)
        shutil.copymode(source, destination)
