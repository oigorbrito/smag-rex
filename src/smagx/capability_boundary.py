"""SMAG-owned capability boundary for embedded runtimes.

Ported from smag-governance/src/capability-boundary.mjs. Every file operation is rooted in the staging workspace,
checked against the protected-path policy on the resolved real path (symlinks included), and unsupported capabilities
fail closed.

Declared divergence (ADR-0013): ``run_command`` stops the whole process group on timeout or abort. The source kills
only the direct child, so a grandchild keeps running after the source reports ``timeout`` (measured with a real
``sleep``).

Compatibility notes (stated in ADR-0013):
- Error texts follow the Node messages (``ENOENT: no such file or directory, realpath '<path>'``) because the agent
  receives them as tool results.
- Directory listing order follows ICU-like ``localeCompare`` for ASCII names (case-insensitive first, lowercase first
  on ties). Search results follow byte order, as libuv's sorted ``readdir`` does.
- Text length limits count UTF-16 code units, as in JavaScript.
- ``search`` uses Python ``re`` syntax, which differs from JavaScript ``RegExp`` for some patterns. Not covered here.
"""

from __future__ import annotations

import asyncio
import errno
import os
import re
import signal as signal_module
import subprocess
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Optional

from .openhands_env import looks_sensitive_environment_key
from .path_policy import CompiledPolicy, compile_path_policy, evaluate_path_policy

MAX_OUTPUT_UTF16 = 20000
MAX_LIST_ITEMS = 500
MAX_SEARCH_MATCHES = 500
_NODE_DESCRIPTIONS = {
    "ENOENT": "no such file or directory",
    "ENOTDIR": "not a directory",
    "EISDIR": "illegal operation on a directory",
    "EACCES": "permission denied",
}


class BoundaryError(Exception):
    """An Error thrown by the boundary (the source's plain ``Error``)."""


class FsError(BoundaryError):
    """A filesystem failure carrying a Node-style ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _fs_error(code: str, syscall: str, path: Optional[str] = None) -> FsError:
    description = _NODE_DESCRIPTIONS.get(code, code.lower())
    if syscall == "read":
        return FsError(code, f"{code}: {description}, read")
    return FsError(code, f"{code}: {description}, {syscall} '{path}'")


def _os_error_code(error: OSError) -> str:
    return errno.errorcode.get(error.errno or 0, "EIO")


def _realpath(path: str, syscall: str = "realpath") -> str:
    try:
        return os.path.realpath(path, strict=True)
    except OSError as error:
        raise _fs_error(_os_error_code(error), syscall, path) from None


def _is_enoent(error: BaseException) -> bool:
    return isinstance(error, FsError) and error.code == "ENOENT"


def _relative(root: str, filename: str) -> str:
    value = os.path.relpath(filename, root).replace("\\", "/")
    return "." if value in ("", ".") else value


def _truncate(value: Any) -> str:
    text = "" if value is None else str(value)
    encoded = text.encode("utf-16-le", "surrogatepass")
    if len(encoded) <= MAX_OUTPUT_UTF16 * 2:
        return text
    cut = encoded[: MAX_OUTPUT_UTF16 * 2].decode("utf-16-le", "surrogatepass")
    return cut + "\n...[truncated]"


def _byte_length(content: str) -> int:
    return len(content.encode("utf-8", "surrogatepass"))


def _locale_key(name: str) -> tuple:
    # Approximates ICU collation for ASCII names: case-insensitive, lowercase before uppercase on ties.
    return (name.casefold(), name.swapcase())


def _assert_contained(root: str, candidate: str) -> None:
    base = os.path.abspath(root)
    target = os.path.abspath(candidate)
    prefix = base if base.endswith(os.sep) else base + os.sep
    if target != base and not target.startswith(prefix):
        raise BoundaryError("path escapes staging workspace")


def _build_command_environment(base: Mapping[str, str], overrides: Mapping[str, str], extra_sensitive: Iterable[str]) -> dict:
    environment = {**base, **overrides}
    explicit = {"OPENAI_API_KEY", "SMAG_NATIVE_API_KEY", "ANTHROPIC_API_KEY", *extra_sensitive}
    for key in list(environment.keys()):
        if key in explicit or looks_sensitive_environment_key(key):
            del environment[key]
    return environment


class CapabilityBoundary:
    def __init__(
        self,
        workspace_root: str,
        *,
        policy: Any = None,
        network: str = "deny",
        environment: Optional[Mapping[str, str]] = None,
        sensitive_environment_keys: Iterable[str] = (),
        base_environment: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._root = os.path.abspath(workspace_root)
        self._network = network
        self._policy: Optional[CompiledPolicy] = None if policy is None else compile_path_policy(policy)
        self._environment = _build_command_environment(
            os.environ if base_environment is None else base_environment,
            environment or {},
            sensitive_environment_keys,
        )

    # ---- policy ----------------------------------------------------------------------------------

    def _policy_allows(self, relative_path: str) -> bool:
        if self._policy is None:
            return True
        return evaluate_path_policy(relative_path, self._policy).allowed

    def _assert_policy_verdict(self, relative_path: str) -> None:
        verdict = evaluate_path_policy(relative_path, self._policy)
        if not verdict.allowed:
            raise BoundaryError("path policy denied: " + relative_path + " (" + str(verdict.reason) + ")")

    def _assert_policy_allowed(self, filename: str) -> None:
        if self._policy is None:
            return
        self._assert_policy_verdict(_relative(self._root, filename))
        real_root = _realpath(self._root)
        real_target = _realpath(filename)
        self._assert_policy_verdict(_relative(real_root, real_target))

    def _assert_policy_allowed_for_write(self, filename: str) -> None:
        if self._policy is None:
            return
        self._assert_policy_verdict(_relative(self._root, filename))
        real_root = _realpath(self._root)
        try:
            real_target = _realpath(filename)
        except FsError as error:
            if error.code != "ENOENT":
                raise
        else:
            self._assert_policy_verdict(_relative(real_root, real_target))
            return
        real_candidate = self._resolve_real_write_candidate(filename)
        self._assert_policy_verdict(_relative(real_root, real_candidate))

    @staticmethod
    def _resolve_real_write_candidate(filename: str) -> str:
        missing: list = []
        current = os.path.dirname(filename)
        while True:
            try:
                real_parent = _realpath(current)
            except FsError as error:
                if error.code != "ENOENT":
                    raise
                parent = os.path.dirname(current)
                if parent == current:
                    raise
                missing.append(os.path.basename(current))
                current = parent
                continue
            return os.path.join(real_parent, *reversed(missing), os.path.basename(filename))

    # ---- containment -----------------------------------------------------------------------------

    def _resolve_contained(self, value: Any, *, for_write: bool = False) -> str:
        if not isinstance(value, str) or not value.strip():
            raise BoundaryError("path must be a non-empty string")
        resolved = os.path.normpath(os.path.join(self._root, value))
        _assert_contained(self._root, resolved)
        real_root = _realpath(self._root)
        if not for_write:
            real_target = _realpath(resolved)
            _assert_contained(real_root, real_target)
            return resolved
        parent = os.path.dirname(resolved)
        while True:
            try:
                _assert_contained(real_root, _realpath(parent))
                return resolved
            except FsError as error:
                if error.code != "ENOENT":
                    raise
                nxt = os.path.dirname(parent)
                if nxt == parent:
                    raise
                parent = nxt

    # ---- operations ------------------------------------------------------------------------------

    async def list_files(self, relative_path: Any = ".", depth: int = 3) -> dict:
        resolved = self._resolve_contained(relative_path)
        items: list = []
        self._walk(self._root, resolved, depth, items)
        return {
            "ok": True,
            "path": _relative(self._root, resolved),
            "items": items[:MAX_LIST_ITEMS],
            "truncated": len(items) > MAX_LIST_ITEMS,
        }

    def _walk(self, policy_root: str, current: str, depth: int, items: list) -> None:
        if depth < 0 or len(items) > MAX_LIST_ITEMS:
            return
        entries = self._scandir(current)
        for entry in sorted(entries, key=lambda e: _locale_key(e.name)):
            if entry.name in (".git", "node_modules"):
                continue
            full = os.path.join(current, entry.name)
            rel = _relative(policy_root, full)
            is_dir = entry.is_dir(follow_symlinks=False)
            if self._policy_allows(rel):
                items.append(("D " if is_dir else "F ") + rel)
            if is_dir:
                self._walk(policy_root, full, depth - 1, items)

    @staticmethod
    def _scandir(path: str) -> list:
        try:
            with os.scandir(path) as iterator:
                return list(iterator)
        except OSError as error:
            raise _fs_error(_os_error_code(error), "scandir", path) from None

    async def read_file(self, relative_path: Any, start_line: Any = None, end_line: Any = None) -> dict:
        filename = self._resolve_contained(relative_path)
        self._assert_policy_allowed(filename)
        text = self._read_text(filename)
        lines = re.split(r"\r?\n", text)
        start = max(1, start_line) if start_line else 1
        end = min(len(lines), end_line) if end_line else len(lines)
        if end < start:
            raise BoundaryError("end_line must be >= start_line")
        return {
            "ok": True,
            "path": _relative(self._root, filename),
            "start_line": start,
            "end_line": end,
            "total_lines": len(lines),
            "content": _truncate("\n".join(lines[start - 1:end])),
        }

    @staticmethod
    def _read_text(filename: str) -> str:
        try:
            with open(filename, "rb") as handle:
                data = handle.read()
        except IsADirectoryError:
            raise _fs_error("EISDIR", "read") from None
        except OSError as error:
            raise _fs_error(_os_error_code(error), "open", filename) from None
        return data.decode("utf-8", "replace")

    async def write_file(self, relative_path: Any, content: str) -> dict:
        filename = self._resolve_contained(relative_path, for_write=True)
        self._assert_policy_allowed_for_write(filename)
        os.makedirs(os.path.dirname(filename), exist_ok=True)
        with open(filename, "wb") as handle:
            handle.write(content.encode("utf-8", "surrogatepass"))
        return {"ok": True, "path": _relative(self._root, filename), "bytes": _byte_length(content)}

    async def replace_text(self, relative_path: Any, old_text: str, new_text: str) -> dict:
        if not old_text:
            raise BoundaryError("old_text must not be empty")
        filename = self._resolve_contained(relative_path)
        self._assert_policy_allowed(filename)
        current = self._read_text(filename)
        first = current.find(old_text)
        if first < 0:
            raise BoundaryError("old_text not found")
        if current.find(old_text, first + len(old_text)) >= 0:
            raise BoundaryError("old_text is ambiguous; more than one occurrence found")
        updated = current[:first] + new_text + current[first + len(old_text):]
        with open(filename, "wb") as handle:
            handle.write(updated.encode("utf-8", "surrogatepass"))
        return {"ok": True, "path": _relative(self._root, filename), "replacements": 1}

    async def search(self, pattern: Any, relative_path: Any = ".") -> dict:
        resolved = self._resolve_contained(relative_path)
        if not isinstance(pattern, str) or not pattern:
            raise BoundaryError("search pattern must be a non-empty string")
        matcher = re.compile(pattern, re.IGNORECASE)
        matches: list = []
        self._search(self._root, resolved, matcher, matches)
        return {"ok": True, "matches": matches[:MAX_SEARCH_MATCHES], "truncated": len(matches) > MAX_SEARCH_MATCHES}

    def _search(self, policy_root: str, current: str, matcher: "re.Pattern", matches: list) -> None:
        if len(matches) > MAX_SEARCH_MATCHES:
            return
        # libuv returns readdir results sorted by byte order.
        for entry in sorted(self._scandir(current), key=lambda e: e.name):
            if entry.name in (".git", "node_modules"):
                continue
            full = os.path.join(current, entry.name)
            if entry.is_dir(follow_symlinks=False):
                self._search(policy_root, full, matcher, matches)
                continue
            rel = _relative(policy_root, full)
            if not self._policy_allows(rel):
                continue
            try:
                self._assert_policy_allowed(full)
            except BoundaryError:
                continue
            try:
                text = self._read_text(full)
            except FsError:
                text = ""
            for index, line in enumerate(re.split(r"\r?\n", text)):
                if matcher.search(line):
                    matches.append({"path": rel, "line": index + 1, "text": _truncate(line)})

    async def run_command(self, command: Any, args: Any = (), timeout_ms: float = 30000, abort: Optional["AbortSignal"] = None) -> dict:
        if not isinstance(command, str) or not command.strip():
            raise BoundaryError("command must be a non-empty string")
        if not isinstance(args, (list, tuple)) or any(not isinstance(a, str) for a in args):
            raise BoundaryError("args must be an array of strings")
        argv = list(args)
        if abort is not None and abort.aborted:
            return _command_failure(command, argv, None, "cancelled", "", "", "The operation was aborted")
        try:
            process = await asyncio.create_subprocess_exec(
                command, *argv,
                cwd=self._root,
                env=self._environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as error:
            return _command_failure(command, argv, None, "failed", "", "", str(error))
        outcome = await _wait_group(process, timeout_ms / 1000, abort)
        if outcome["kind"] == "exited":
            code = process.returncode
            stdout = outcome["stdout"]
            stderr = outcome["stderr"]
            if code == 0:
                return {"ok": True, "command": command, "args": argv, "stdout": _truncate(stdout), "stderr": _truncate(stderr)}
            message = "Command failed: " + " ".join([command, *argv]) + "\n" + stderr
            return _command_failure(command, argv, code, "failed", stdout, stderr, message)
        kind = outcome["kind"]
        message = "The operation was aborted" if kind == "cancelled" else "Command failed: " + " ".join([command, *argv]) + "\n" + outcome["stderr"]
        return _command_failure(command, argv, None, kind, outcome["stdout"], outcome["stderr"], message)

    async def network_request(self) -> None:
        if self._network != "allow":
            raise BoundaryError("network capability is not granted by SMAG")
        raise BoundaryError("network capability is unsupported by this boundary")


# The capability contract used by openhands_mcp_contract.py names these operations as in the source (listFiles, ...).
# The aliases below make the Python boundary satisfy that contract directly; behaviour lives in the snake_case methods.
CapabilityBoundary.listFiles = CapabilityBoundary.list_files
CapabilityBoundary.readFile = CapabilityBoundary.read_file
CapabilityBoundary.writeFile = CapabilityBoundary.write_file
CapabilityBoundary.replaceText = CapabilityBoundary.replace_text
CapabilityBoundary.runCommand = CapabilityBoundary.run_command
CapabilityBoundary.networkRequest = CapabilityBoundary.network_request


def _command_failure(command: str, argv: list, code: Optional[int], kind: str, stdout: str, stderr: str, message: str) -> dict:
    return {
        "ok": False,
        "command": command,
        "args": argv,
        "code": code,
        "kind": kind,
        "stdout": _truncate(stdout),
        "stderr": _truncate(stderr),
        "error": message,
    }


async def _wait_group(process: "asyncio.subprocess.Process", timeout_s: float, abort: Optional["AbortSignal"]) -> dict:
    """Wait for the process or a timeout/abort. On timeout or abort the whole process group is terminated."""
    communicate = asyncio.ensure_future(process.communicate())
    waiters: set = {communicate}
    abort_wait = None
    if abort is not None:
        abort_wait = asyncio.ensure_future(abort.wait())
        waiters.add(abort_wait)
    done, _ = await asyncio.wait(waiters, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
    if communicate in done:
        if abort_wait is not None:
            abort_wait.cancel()
        stdout, stderr = communicate.result()
        return {"kind": "exited", "stdout": stdout.decode("utf-8", "replace"), "stderr": stderr.decode("utf-8", "replace")}
    kind = "cancelled" if abort_wait is not None and abort_wait in done else "timeout"
    _terminate_group(process)
    stdout, stderr = await communicate
    if abort_wait is not None:
        abort_wait.cancel()
    return {"kind": kind, "stdout": stdout.decode("utf-8", "replace"), "stderr": stderr.decode("utf-8", "replace")}


def _terminate_group(process: "asyncio.subprocess.Process") -> None:
    try:
        os.killpg(process.pid, signal_module.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError:
        process.kill()


class AbortSignal:
    """Minimal AbortSignal used by the boundary: ``aborted``, ``reason``, ``abort()`` and awaitable ``wait()``."""

    def __init__(self) -> None:
        self.aborted = False
        self.reason: Any = None
        self._event: Optional[asyncio.Event] = None

    def abort(self, reason: Any = None) -> None:
        if self.aborted:
            return
        self.aborted = True
        self.reason = reason
        if self._event is not None:
            self._event.set()

    async def wait(self) -> None:
        if self.aborted:
            return
        if self._event is None:
            self._event = asyncio.Event()
        await self._event.wait()


def create_smag_capability_boundary(workspace_root: str, **options: Any) -> CapabilityBoundary:
    return CapabilityBoundary(workspace_root, **options)
