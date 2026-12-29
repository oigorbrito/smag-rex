"""Windows command resolution and shell-argument validation, ported from smag-governance/src/process.mjs.

Pure logic only. It decides which program and arguments a Windows run would use:

* ``resolve_windows_runtime_invocation``: a bare command name is looked up on PATH (``Path`` first, then ``PATH``)
  as ``<name>.ps1`` (run through PowerShell) or ``<name>.cmd|.CMD|.bat|.BAT`` (run through the shell).
* ``windows_runner_plan``: the ``win32`` branch of ``createProcessRunner``: ``npm`` and ``npx`` map to ``.cmd``
  shims, ``.cmd``/``.bat`` suffixes use the shell, anything else is resolved, and shell invocations are refused
  when a command or argument contains a shell metacharacter.

Status (ADR-0019): the decisions are verified against recordings from the JavaScript source, using a stubbed file
system. No Windows process was started. ``run_process`` in ``process_runner.py`` does not call this module, so the
POSIX runner is unchanged and Windows execution remains UNVERIFIED.

Path semantics are Windows (``ntpath``), as ``path.win32`` is in Node.
"""

from __future__ import annotations

import ntpath
import os
import re
from typing import Any, Awaitable, Callable, Mapping, Optional

UNSAFE_SHELL_META = re.compile(r'[&|<>^%!()"\r\n]')
_DEFAULT_SYSTEM_ROOT = "C:\\Windows"
_SHIM_EXTENSIONS = (".cmd", ".CMD", ".bat", ".BAT")

FileExists = Callable[[str], Awaitable[bool]]


def _nullish(*values: Any) -> Any:
    """JavaScript ``??`` chain: the first value that is neither None nor undefined."""
    for value in values:
        if value is not None:
            return value
    return None


async def _default_file_exists(path: str) -> bool:
    return os.path.exists(path)


async def resolve_windows_runtime_invocation(
    command: Any,
    args: list,
    *,
    env: Optional[Mapping[str, Any]] = None,
    file_exists: Optional[FileExists] = None,
) -> dict:
    if not isinstance(command, str) or not command:
        return {"command": command, "args": args, "useShell": False}
    if ntpath.splitext(command)[1] or "/" in command or "\\" in command:
        return {"command": command, "args": args, "useShell": False}

    environ = env if env is not None else os.environ
    exists = file_exists or _default_file_exists
    path_value = _nullish(environ.get("Path"), environ.get("PATH"), "")
    for entry in [part for part in path_value.split(";") if part]:
        ps1 = ntpath.join(entry, command + ".ps1")
        if await exists(ps1):
            system_root = _nullish(environ.get("SystemRoot"), environ.get("SYSTEMROOT"), _DEFAULT_SYSTEM_ROOT)
            powershell = ntpath.join(system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
            return {
                "command": powershell,
                "args": ["-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", ps1, *args],
                "useShell": False,
            }
        for ext in _SHIM_EXTENSIONS:
            shim = ntpath.join(entry, command + ext)
            if await exists(shim):
                return {"command": shim, "args": args, "useShell": True}

    return {"command": command, "args": args, "useShell": False}


def validate_shell_invocation(command: Any, args: list) -> Optional[str]:
    """Return the refusal reason, or None when the shell invocation is acceptable."""
    if not isinstance(command, str) or not command:
        return "shell command must be a non-empty string"
    if UNSAFE_SHELL_META.search(command):
        return "shell command contains unsafe metacharacters"
    for arg in args:
        if not isinstance(arg, str):
            return "shell arguments must be strings"
        if UNSAFE_SHELL_META.search(arg):
            return "shell argument contains unsafe metacharacters"
    return None


async def windows_runner_plan(
    command: str,
    args: list,
    *,
    env: Optional[Mapping[str, Any]] = None,
    file_exists: Optional[FileExists] = None,
) -> dict:
    """The command selection of the ``win32`` branch of runProcess, before spawning."""
    use_shell = False
    if command == "npm":
        command, use_shell = "npm.cmd", True
    elif command == "npx":
        command, use_shell = "npx.cmd", True
    elif command.endswith(".cmd") or command.endswith(".bat"):
        use_shell = True
    else:
        resolved = await resolve_windows_runtime_invocation(command, args, env=env, file_exists=file_exists)
        command, args, use_shell = resolved["command"], resolved["args"], resolved["useShell"]

    reason = validate_shell_invocation(command, args) if use_shell else None
    if reason:
        return {"kind": "unsafe-shell-args", "error": reason}
    return {"kind": "spawn", "command": command, "args": args, "shell": use_shell}
