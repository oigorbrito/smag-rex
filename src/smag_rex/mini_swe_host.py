"""Host side of the mini-SWE-agent bridge, ported from smag-governance/src/mini-swe-process-bridge.mjs.

The host starts a Python bridge process and speaks a line-delimited JSON protocol with it:
READY, BRIDGE_ERROR, EVENT, ACTION_REQUEST / ACTION_RESULT, RESULT, RUN_ERROR, RUN.
The Python bridge itself (mini_swe_bridge.py) needs the mini-swe-agent package; that package is
not installed in this repository's environment, so the protocol is exercised with a simulator
(tests/fixtures/mini_swe_protocol_sim.py) and the real bridge is checked only for its
"library missing" path (tests/fixtures/mini_swe_bridge_reference.py).

Port notes:
- Parity is checked by tests/fixtures/mini_swe_bridge_parity.json, recorded from the JavaScript original
  (tests/test_mini_swe_host_parity.py).
- Declared divergence (ADR-0007): after a spawn failure the source keeps the failed readiness promise and never
  starts a new child until dispose(). This port clears that state, so a later attempt spawns again.
- Stdout is read to end-of-stream before the process exit is handled. The source handles 'exit'; a 200-run
  measurement did not lose a result, but the port removes the ordering dependency by construction.
"""

from __future__ import annotations

import asyncio
import codecs
import errno
import json
import os
import re
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Optional

DEFAULT_BRIDGE_PATH = Path(__file__).with_name("mini_swe_bridge.py")
SENSITIVE_ENV_KEY = re.compile(r"(?:^|_)(?:API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)(?:$|_)", re.IGNORECASE)
SENSITIVE_CONFIG_KEY = re.compile(r"(?:api[_-]?key|token|secret|password|credential)", re.IGNORECASE)


class MiniSweHost:
    def __init__(
        self,
        *,
        model: str,
        execute_action: Callable[[Any, dict], Awaitable[Any]],
        python: str = "python3",
        bridge_path: Optional[str] = None,
        environment: Optional[Mapping[str, str]] = None,
        provider_environment_keys: Optional[list] = None,
        agent_mode: str = "restricted",
        allowed_commands: Optional[list] = None,
        model_config: Optional[Mapping[str, Any]] = None,
        parent_env: Optional[Mapping[str, str]] = None,
    ) -> None:
        if not isinstance(model, str) or not model.strip():
            raise TypeError("mini-swe process bridge requires model")
        if not callable(execute_action):
            raise TypeError("mini-swe process bridge requires executeAction")
        _assert_non_secret_model_config(model_config or {})
        self._model = model
        self._execute_action = execute_action
        self._python = python
        self._bridge_path = str(Path(bridge_path or DEFAULT_BRIDGE_PATH).resolve())
        self._environment = dict(environment or {})
        self._provider_keys = list(provider_environment_keys or [])
        self._agent_mode = agent_mode
        self._allowed_commands = list(allowed_commands or [])
        self._model_config = dict(model_config or {})
        self._parent_env = dict(os.environ) if parent_env is None else dict(parent_env)

        self._proc: Optional[asyncio.subprocess.Process] = None
        self._ready: Optional[asyncio.Future] = None
        self._active: Optional[dict] = None
        self._starting = False
        self._pending_cancel = False
        self._disposed = False
        self._tasks: set = set()

    # ---- lifecycle ----

    async def build(self) -> None:
        await self._start()

    async def readiness(self) -> dict:
        ready = await self._start()
        return {
            "status": ready["status"],
            "version": ready.get("version"),
            "model": ready.get("model"),
            "mode": ready.get("mode"),
            "allowedCommands": ready.get("allowedCommands", []),
        }

    async def execute(self, *, task: str, harness: Any = None, signal: Any = None, on_event: Optional[Callable[[dict], None]] = None) -> dict:
        if self._active is not None or self._starting:
            raise RuntimeError("mini-swe bridge already has an active run")
        self._starting = True
        try:
            await self._start()
        except BaseException:
            self._starting = False
            self._pending_cancel = False
            raise
        if self._disposed or (signal is not None and signal.aborted) or self._pending_cancel:
            self._starting = False
            self._pending_cancel = False
            return {"status": "CANCELLED", "usage": None, "cost": "UNKNOWN_COST"}

        self._starting = False
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        session_id = f"mini-swe-{os.urandom(8).hex()}"
        run = {"future": future, "on_event": on_event, "signal": signal, "cancelled": False}

        def abort() -> None:
            if self._active is None:
                return
            self._active["cancelled"] = True
            self._kill()

        run["abort"] = abort
        self._active = run
        if signal is not None:
            signal.on_abort(abort)
        await self._write({"type": "RUN", "task": task, "harness": harness, "sessionId": session_id})
        return await future

    def cancel(self) -> None:
        if self._starting and self._active is None:
            self._pending_cancel = True
            return
        if self._active is None:
            return
        self._active["cancelled"] = True
        self._kill()

    async def dispose(self) -> None:
        self._disposed = True
        pending = self._active
        if pending is not None:
            pending["cancelled"] = True
            self._active = None
            if not pending["future"].done():
                pending["future"].set_result({"status": "CANCELLED", "usage": None, "cost": "UNKNOWN_COST"})
        proc = self._proc
        if proc is not None:
            self._proc = None
            if proc.returncode is None:
                proc.kill()
        self._starting = False
        self._pending_cancel = False
        self._ready = None
        # Let the background readers and exit watcher finish, so no task outlives dispose().
        pending_tasks = [t for t in self._tasks if t is not asyncio.current_task()]
        if pending_tasks:
            await asyncio.wait(pending_tasks, timeout=2.0)

    # ---- internals ----

    async def _start(self) -> dict:
        if self._proc is not None:
            return await self._ready
        if self._disposed:
            raise RuntimeError("mini-swe process bridge is disposed")

        loop = asyncio.get_running_loop()
        self._ready = loop.create_future()
        args = [self._bridge_path, "--model", self._model, "--mode", self._agent_mode, "--model-config-json", json.dumps(self._model_config)]
        for command in self._allowed_commands:
            if isinstance(command, str) and command.strip():
                args += ["--allowed-command", command]

        env = build_bridge_environment(self._parent_env, self._environment, self._provider_keys)
        try:
            proc = await asyncio.create_subprocess_exec(
                self._python, *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except OSError as error:
            # Declared divergence (ADR-0007): the source keeps this failure cached; the port resets and can retry.
            ready, self._ready = self._ready, None
            ready.cancel()
            # Node reports spawn failures as "spawn <command> <code>"; the port keeps that text for parity.
            raise OSError(f"spawn {self._python} {errno.errorcode.get(error.errno, 'UNKNOWN')}") from error

        self._proc = proc
        readers = asyncio.gather(self._read_stdout(proc), self._read_stderr(proc))
        self._track(self._wait_exit(proc, readers))
        return await self._ready

    def _track(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _read_stdout(self, proc) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        buffer = ""
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                break
            buffer += decoder.decode(chunk)
            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                line = line.strip()
                if line:
                    self._handle_line(line)
        buffer += decoder.decode(b"", final=True)
        line = buffer.strip()
        if line:
            self._handle_line(line)

    async def _read_stderr(self, proc) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            chunk = await proc.stderr.read(65536)
            if not chunk:
                break
            if self._active is not None:
                self._emit({"type": "MINI_SWE_STDERR", "text": decoder.decode(chunk)})

    async def _wait_exit(self, proc, readers) -> None:
        code = await proc.wait()
        # Stream EOF first: every RESULT/RUN_ERROR the bridge wrote is handled before the run is resolved.
        await readers
        if code is not None and code < 0:
            code_text, signal_text = "null", f"SIG{-code}"
        else:
            code_text, signal_text = str(code), "null"
        pending = self._active
        self._active = None
        self._starting = False
        self._pending_cancel = False
        if self._proc is proc:
            self._proc = None
            ready, self._ready = self._ready, None
        else:
            ready = None
        if pending is None and ready is not None and not ready.done():
            ready.set_exception(RuntimeError(f"mini-swe bridge exited before readiness/result (code={code_text}, signal={signal_text})"))
        if pending is not None and not pending["future"].done():
            if pending["cancelled"]:
                pending["future"].set_result({"status": "CANCELLED", "usage": None, "cost": "UNKNOWN_COST"})
            else:
                pending["future"].set_exception(RuntimeError(f"mini-swe bridge exited before result (code={code_text}, signal={signal_text})"))

    def _handle_line(self, line: str) -> None:
        try:
            message = json.loads(line)
        except ValueError:
            self._emit({"type": "MINI_SWE_PROTOCOL_TEXT", "text": line})
            return
        if not isinstance(message, dict):
            return
        kind = message.get("type")

        if kind == "READY":
            if self._ready is not None and not self._ready.done():
                self._ready.set_result({
                    "status": "READY",
                    "version": message.get("version"),
                    "model": message.get("model"),
                    "mode": message.get("mode"),
                    "allowedCommands": message.get("allowedCommands") if isinstance(message.get("allowedCommands"), list) else [],
                })
            return

        if kind == "BRIDGE_ERROR" and self._active is None:
            if self._ready is not None and not self._ready.done():
                self._ready.set_exception(RuntimeError(message.get("error") or "mini-swe bridge failed"))
            return

        if kind == "EVENT":
            self._emit(message.get("event") or {})
            return

        if kind == "ACTION_REQUEST":
            if self._active is None:
                self._track(self._write({"type": "ACTION_RESULT", "id": message.get("id"), "error": "no active SMAG run"}))
                return
            self._emit({"type": "MINI_SWE_ACTION_REQUESTED", "action": message.get("action")}, self._active)
            self._track(self._handle_action(message, self._active))
            return

        if kind == "RESULT":
            run = self._active
            self._active = None
            if run is not None and not run["future"].done():
                run["future"].set_result({
                    "status": message.get("status"),
                    "exitStatus": message.get("exitStatus"),
                    "submission": message.get("submission") if message.get("submission") is not None else "",
                    "sessionId": message.get("sessionId"),
                    "usage": message.get("usage"),
                    "cost": message.get("cost") if message.get("cost") is not None else "UNKNOWN_COST",
                })
            return

        if kind == "RUN_ERROR":
            run = self._active
            self._active = None
            if run is not None and not run["future"].done():
                run["future"].set_exception(RuntimeError(message.get("error") or "mini-swe run failed"))

    async def _handle_action(self, message: dict, run: dict) -> None:
        try:
            result = await self._execute_action(message.get("action"), {
                "cwd": message.get("cwd"),
                "timeoutMs": message.get("timeoutMs"),
                "signal": run.get("signal"),
            })
        except Exception as error:  # the action's failure is reported to the bridge, not raised here
            text = str(error)
            await self._write({"type": "ACTION_RESULT", "id": message.get("id"), "error": text})
            self._emit({"type": "MINI_SWE_ACTION_FAILED", "error": text}, run)
            return
        await self._write({"type": "ACTION_RESULT", "id": message.get("id"), "result": result})
        self._emit({"type": "MINI_SWE_ACTION_COMPLETED", "result": result}, run)

    def _emit(self, event: dict, run: Optional[dict] = None) -> None:
        target = run if run is not None else self._active
        if target is None or target.get("on_event") is None:
            return
        try:
            target["on_event"](event)
        except Exception:
            pass

    async def _write(self, message: dict) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdin.is_closing():
            raise RuntimeError("mini-swe bridge stdin is not writable")
        proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        await proc.stdin.drain()

    def _kill(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            self._proc.kill()


def build_bridge_environment(base: Mapping[str, str], overrides: Mapping[str, str], provider_keys: list) -> dict:
    if not isinstance(provider_keys, list) or any(not isinstance(k, str) for k in provider_keys):
        raise TypeError("providerEnvironmentKeys must be an array of strings")
    allowed = set(provider_keys)
    merged = {**base, **overrides}
    return {k: v for k, v in merged.items() if not (SENSITIVE_ENV_KEY.search(k) and k not in allowed)}


def _assert_non_secret_model_config(value: Any, path: tuple = ()) -> None:
    if not isinstance(value, Mapping):
        return
    for key, child in value.items():
        nxt = (*path, key)
        if SENSITIVE_CONFIG_KEY.search(key):
            raise ValueError("mini-swe modelConfig must not contain secrets: " + ".".join(nxt))
        _assert_non_secret_model_config(child, nxt)
