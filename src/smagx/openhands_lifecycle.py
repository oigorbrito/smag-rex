"""OpenHands process and temp-directory lifecycle, ported from smag-governance/src/openhands-process-lifecycle.mjs.

Declared divergence (ADR-0009): the source signals only the direct child. A descendant that outlives it keeps
running while the source reports STOPPED. The port signals the child's process group when the child leads its
own session (start_new_session=True), and reports STOPPED only when the group is empty.
"""

from __future__ import annotations

import asyncio
import errno
import os
import shutil
import signal as _signal
import time
from pathlib import Path
from typing import Any, Optional


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _leads_own_group(pid: int) -> bool:
    try:
        return os.getpgid(pid) == pid
    except ProcessLookupError:
        return False


def _signal_tree(proc: asyncio.subprocess.Process, sig: int) -> None:
    """Signal the process group when the child leads it; otherwise only the child (never a group it does not own)."""
    if _leads_own_group(proc.pid):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
    elif proc.returncode is None:
        try:
            proc.send_signal(sig)
        except ProcessLookupError:
            pass


async def _wait_closed(proc: asyncio.subprocess.Process, timeout_s: float) -> bool:
    if proc.returncode is not None:
        return True
    try:
        await asyncio.wait_for(proc.wait(), timeout_s)
        return True
    except asyncio.TimeoutError:
        return False


async def stop_child_process(proc: Optional[asyncio.subprocess.Process], timeout_s: float = 5.0) -> dict:
    if proc is None:
        return {"status": "NOT_RUNNING"}

    pgid = proc.pid
    if proc.returncode is None or _group_alive(pgid):
        _signal_tree(proc, _signal.SIGTERM)

    closed = await _wait_closed(proc, timeout_s)
    if not closed and proc.returncode is None:
        _signal_tree(proc, _signal.SIGKILL)
        closed = await _wait_closed(proc, timeout_s)

    # Give the kernel a moment to deliver the signal to the whole group before checking it.
    deadline = time.monotonic() + timeout_s
    while _leads_own_group(pgid) and _group_alive(pgid) and time.monotonic() < deadline:
        await asyncio.sleep(0.02)

    group_left = _leads_own_group(pgid) and _group_alive(pgid)
    exited = proc.returncode is not None
    if group_left:
        status = "DESCENDANTS_REMAIN"
    elif exited:
        status = "STOPPED"
    else:
        status = "STOP_TIMEOUT"
    rc = proc.returncode
    return {
        "status": status,
        "exitCode": rc if rc is not None and rc >= 0 else None,
        "signalCode": _signal.Signals(-rc).name if rc is not None and rc < 0 else None,
    }


def remove_openhands_temp_directory(directory: Optional[str], *, max_retries: int = 12, retry_delay: float = 0.15) -> dict:
    if not directory:
        return {"ok": True, "status": "NOT_CONFIGURED"}
    path = Path(directory)
    last_error: Optional[OSError] = None
    for attempt in range(max_retries + 1):
        try:
            if path.exists() or path.is_symlink():
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink()
            return {"ok": True, "status": "REMOVED"}
        except OSError as error:
            last_error = error
            if attempt < max_retries:
                time.sleep(retry_delay)
    assert last_error is not None
    return {
        "ok": False,
        "status": "CLEANUP_WARNING",
        "code": errno.errorcode.get(last_error.errno) if last_error.errno else None,
        "reason": str(last_error),
        "directory": directory,
    }
