"""Executor startup readiness barrier and executable resolution, ported from smag-governance/src/startup-readiness.mjs.

Contract: validate the runtime and workspace -> choose readiness arguments -> run them through the process runner
(the same environment policy as a task run) -> READY with the first output line as the version.

For known executors (codex, opencode, agy) the readiness command is ``<command> --version``. For any other runtime the
barrier only proves that the executable resolves, so arbitrary commands are never invoked with unsupported arguments.

Declared divergence (ADR-0020): the source looks the executor id up in a plain object, so ids that name prototype
properties (``constructor``, ``toString``) are treated as known and a function is passed as the arguments. The port
looks up only its own table and treats those ids as unknown (resolution only). The source outcome is kept in the
fixture as evidence.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import re
import stat as _stat
import sys
from typing import Any, Awaitable, Callable, Mapping, Optional

from .process_runner import run_process as _run_process

DEFAULT_TIMEOUT_MS = 5000
KNOWN_VERSION_ARGS = {"codex": ["--version"], "opencode": ["--version"], "agy": ["--version"]}

RunProcess = Callable[[dict], Awaitable[dict]]
FileExists = Callable[[str], Awaitable[bool]]


def _nullish(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _or(*values: Any) -> Any:
    """JavaScript ``||``: the first truthy value, else the last."""
    for value in values[:-1]:
        if value:
            return value
    return values[-1]


async def _default_file_exists(path: str) -> bool:
    return os.path.exists(path)


async def _default_run_process(request: dict) -> dict:
    """Adapt the source's request shape to the Python process runner."""
    kwargs: dict = {"cwd": request.get("cwd"), "timeout_ms": request.get("timeoutMs", 0)}
    if "envMode" in request and request["envMode"] is not None:
        kwargs["env_mode"] = request["envMode"]
    if request.get("env") is not None:
        kwargs["env"] = request["env"]
    if request.get("envAllow") is not None:
        kwargs["env_allow"] = request["envAllow"]
    if request.get("sensitiveEnvKeys") is not None:
        kwargs["sensitive_env_keys"] = request["sensitiveEnvKeys"]
    if request.get("sensitiveValues") is not None:
        kwargs["sensitive_values"] = request["sensitiveValues"]
    return await _run_process(request["command"], request.get("args") or [], **kwargs)


def create_executor_readiness_probe(
    *,
    run_process: Optional[RunProcess] = None,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
    platform: Optional[str] = None,
    parent_env: Optional[Mapping[str, str]] = None,
    file_exists: Optional[FileExists] = None,
) -> Callable[..., Awaitable[dict]]:
    run = run_process or _default_run_process
    exists = file_exists or _default_file_exists
    plat = platform if platform is not None else sys.platform
    env_source = parent_env if parent_env is not None else os.environ

    async def executor_readiness_probe(args: Any) -> dict:
        """Donor signature: one object, {input, executor}. The supervisor session calls it that way."""
        args = args if isinstance(args, dict) else {}
        input = args.get("input")
        executor = args.get("executor")
        runtime = (input or {}).get("runtime") if isinstance(input, dict) else None
        if not isinstance(runtime, dict) or not isinstance(runtime.get("command"), str) or runtime["command"].strip() == "":
            return {"ok": False, "reason": "runtime command is not bound"}

        workspace = os.path.abspath(input["targetWorkspace"])
        try:
            info = os.stat(workspace)
        except OSError as error:
            return {"ok": False, "reason": "target workspace is not accessible: " + workspace + ": " + _os_error_text(error, workspace)}
        if not _stat.S_ISDIR(info.st_mode):
            return {"ok": False, "reason": "target workspace is not a directory: " + workspace}

        executor_id = _nullish(executor.get("id") if isinstance(executor, dict) else None, runtime.get("executorName"))
        readiness_args = runtime["readinessArgs"] if isinstance(runtime.get("readinessArgs"), list) else KNOWN_VERSION_ARGS.get(executor_id)

        if readiness_args is None:
            resolved = await resolve_executable(runtime["command"], platform=plat, env=env_source, file_exists=exists)
            if not resolved:
                return {"ok": False, "reason": "runtime command is not resolvable: " + runtime["command"]}
            return {"ok": True, "kind": "resolved", "command": resolved}

        env = _nullish(runtime.get("readinessEnv"), runtime.get("env"))
        request = {"command": runtime["command"], "args": readiness_args, "cwd": workspace, "timeoutMs": timeout_ms}
        if env is not None:
            request["env"] = env
        for source_key, target_key in (("envMode", "envMode"), ("envAllow", "envAllow"), ("sensitiveEnvKeys", "sensitiveEnvKeys"), ("sensitiveValues", "sensitiveValues")):
            if runtime.get(source_key) is not None:
                request[target_key] = runtime[source_key]
        probe = await run(request)

        if not probe.get("ok"):
            error = probe.get("error")
            error_message = error.get("message") if isinstance(error, dict) else getattr(error, "message", None)
            detail = _or(probe.get("stderr"), probe.get("stdout"), error_message, probe.get("kind"), "unknown readiness failure")
            return {"ok": False, "reason": "executor " + str(executor_id) + " failed operational readiness: " + str(detail), "kind": probe.get("kind")}

        return {
            "ok": True,
            "kind": "operational",
            "executor": executor_id,
            "pid": probe.get("pid"),
            "version": _first_non_empty_line(_or(probe.get("stdout"), probe.get("stderr"))),
        }

    return executor_readiness_probe


async def resolve_executable(
    command: Any,
    *,
    platform: Optional[str] = None,
    env: Optional[Mapping[str, Any]] = None,
    file_exists: Optional[FileExists] = None,
) -> Optional[str]:
    if not isinstance(command, str) or command.strip() == "":
        return None
    plat = platform if platform is not None else sys.platform
    environ = env if env is not None else os.environ
    exists = file_exists or _default_file_exists

    # path.extname is POSIX on the recording host (Linux); the same rule is kept for parity.
    if "/" in command or "\\" in command or posixpath.splitext(command)[1]:
        return command if await exists(command) else None

    path_value = _nullish(environ.get("PATH"), environ.get("Path"), "")
    separator = ";" if plat == "win32" else ":"
    entries = [entry for entry in path_value.split(separator) if entry]
    extensions = _normalize_path_ext(_nullish(environ.get("PATHEXT"), ".COM;.EXE;.BAT;.CMD;.PS1")) if plat == "win32" else [""]

    for entry in entries:
        for ext in extensions:
            candidate = ntpath.join(entry, command + ext) if plat == "win32" else _posix_join(entry, command + ext)
            if await exists(candidate):
                return candidate
    return None


def _normalize_path_ext(value: Any) -> list:
    seen: set = set()
    result: list = []
    for ext in [".PS1", *str(value).split(";")]:
        normalized = ext.strip().upper()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result


def _posix_join(entry: str, name: str) -> str:
    return posixpath.join(entry, name)


def _first_non_empty_line(value: Any) -> Optional[str]:
    text = "" if value is None else str(value)
    for line in re.split(r"\r?\n", text):
        trimmed = line.strip()
        if trimmed:
            return trimmed
    return None


def _os_error_text(error: OSError, path: str) -> str:
    if isinstance(error, FileNotFoundError):
        return "ENOENT: no such file or directory, stat '" + path + "'"
    return str(error)
