"""Supervisor session lifecycle, ported from supervisor-session.mjs (ADR-0030).

Declared divergences (ADR-0030):
- D-SS-1 timestamps: every lifecycle event carries ``at`` (wall clock). The fixture strips ``at``; ordering and content
  are compared exactly.
- D-SS-2 platform: definition validation is the POSIX check of ADR-0006; the source's ``platform`` option is not
  represented (inherited from ADR-0027's validation port).
- D-SS-3 errors: a JavaScript non-Error throw is reported through ``str(error)``; both sides use the message.
"""

from __future__ import annotations

import inspect
import time
from typing import Any, Callable, Optional

from .js_values import UNDEFINED, is_finite_number, js_truthy, member, nullish, opt
from .supervise import supervise as default_supervise
from .supervisor_decisions import (
    SupervisorDefinitionValidationError,
    apply_supervisor_completion_decision,
    validate_supervisor_definition,
)

STATE = {
    "CREATED": "CREATED",
    "BUILDING": "BUILDING",
    "STARTING": "STARTING",
    "READY": "READY",
    "RUNNING": "RUNNING",
    "COMPLETED": "COMPLETED",
    "FAILED": "FAILED",
}


class SupervisorSessionBuildError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.name = "SupervisorSessionBuildError"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _message(error: BaseException) -> str:
    return str(error)


def _is_object(value: Any) -> bool:
    return isinstance(value, (dict, list))


def _process_event_to_lifecycle_event(process_event: Any, state: str) -> dict:
    event_type = nullish(opt(process_event, "type"), "PROCESS_EVENT")
    base_detail: dict = {"pid": opt(process_event, "pid")}
    stream = opt(process_event, "stream")
    if js_truthy(stream):
        base_detail["stream"] = stream
    bytes_value = opt(process_event, "bytes")
    if is_finite_number(bytes_value):
        base_detail["bytes"] = bytes_value
    code = opt(process_event, "code")
    if code is not UNDEFINED:
        base_detail["code"] = code
    signal = opt(process_event, "signal")
    if signal is not UNDEFINED:
        base_detail["signal"] = signal
    timeout_ms = opt(process_event, "timeoutMs")
    if timeout_ms is not UNDEFINED:
        base_detail["timeoutMs"] = timeout_ms
    if js_truthy(opt(process_event, "redacted")):
        base_detail["redacted"] = True
    at = nullish(opt(process_event, "at"), _now_ms())
    stored = {"event": f"EXECUTOR_{event_type}", "state": state, "at": at, "detail": base_detail}
    text = opt(process_event, "text")
    if isinstance(text, str):
        observed = {**stored, "detail": {**base_detail, "text": text}}
    else:
        observed = stored
    return {"stored": stored, "observed": observed}


class SupervisorSession:
    def __init__(self, input_: Any, options: Optional[dict] = None):
        self._input = input_
        self._options = {} if options is None else options
        self._supervise = nullish(self._options.get("supervise"), default_supervise)
        self._executor = nullish(self._options.get("executor"), None)
        self._events: list = []
        self._state = STATE["CREATED"]
        self._transition(STATE["CREATED"])

    # -- observation -------------------------------------------------------------------------------------------------
    @property
    def state(self) -> str:
        return self._state

    def snapshot(self) -> dict:
        return {"state": self._state, "events": [dict(e) for e in self._events]}

    def _emit(self, event: dict) -> None:
        callback = self._options.get("onEvent")
        if callable(callback):
            try:
                callback(dict(event))
            except Exception:  # noqa: BLE001 - lifecycle observation never changes correctness
                pass

    def _transition(self, nxt: str, detail: Any = UNDEFINED) -> None:
        self._state = nxt
        event: dict = {
            "event": "SUPERVISOR_READY" if nxt == STATE["READY"] else f"SUPERVISOR_{nxt}",
            "state": nxt,
            "at": _now_ms(),
        }
        if js_truthy(detail):
            event["detail"] = detail
        self._events.append(event)
        self._emit(event)

    # -- build -------------------------------------------------------------------------------------------------------
    async def build(self) -> "SupervisorSession":
        if self._state != STATE["CREATED"]:
            raise SupervisorSessionBuildError(f"cannot build supervisor session from state {self._state}")

        self._transition(STATE["BUILDING"])
        adapter = self._options.get("executorAdapter")
        try:
            if js_truthy(adapter):
                await self._call(adapter, "prepare", {"input": self._input, "executor": self._executor})
                await self._call(adapter, "build", {"input": self._input, "executor": self._executor})
            definition = validate_supervisor_definition(
                self._input, self._executor, parent_env=self._options.get("parentEnv"))
            self._events.append({"event": "SUPERVISOR_VALIDATED", "state": self._state, "at": _now_ms(),
                                 "detail": definition})
            self._emit(self._events[-1])

            self._transition(STATE["STARTING"])
            readiness: Any = UNDEFINED
            if js_truthy(adapter):
                readiness = await self._call(adapter, "readiness", {"input": self._input, "executor": self._executor})
                status = member(readiness, "status")
                if status != "READY":
                    reason = opt(readiness, "reason")
                    raise SupervisorSessionBuildError(
                        reason if not is_nullish_value(reason) else f"executor readiness is {_js_str(status)}")
            probe = self._options.get("readinessProbe")
            if callable(probe):
                readiness = await self._call_fn(probe, {"input": self._input, "executor": self._executor})
                if readiness is False or opt(readiness, "ok") is False:
                    reason = opt(readiness, "reason") if isinstance(readiness, dict) else UNDEFINED
                    text = reason if isinstance(readiness, dict) and js_truthy(reason) else "readiness probe failed"
                    raise SupervisorSessionBuildError(text)

            detail = readiness if _is_object(readiness) and js_truthy(readiness) else UNDEFINED
            self._transition(STATE["READY"], detail)
            return self
        except Exception as error:  # noqa: BLE001 - the source records the failure, then rethrows
            self._transition(STATE["FAILED"], _message(error))
            if isinstance(error, SupervisorDefinitionValidationError):
                raise SupervisorSessionBuildError(str(error)) from error
            raise

    # -- run ---------------------------------------------------------------------------------------------------------
    async def run(self, super_options: Optional[dict] = None) -> dict:
        super_options = {} if super_options is None else super_options
        if self._state != STATE["READY"]:
            raise RuntimeError(f"supervisor session is not READY (state={self._state})")

        self._transition(STATE["RUNNING"])
        upstream_start = super_options.get("onExecutorStart")
        upstream_process = super_options.get("onProcessEvent")

        async def on_executor_start(info: Any) -> None:
            self._events.append({"event": "EXECUTOR_START", "state": self._state, "at": _now_ms(),
                                 "detail": opt(info, "command")})
            self._emit(self._events[-1])
            if callable(upstream_start):
                outcome = upstream_start(info)
                if inspect.isawaitable(outcome):
                    await outcome

        def on_process_event(process_event: Any) -> None:
            event = _process_event_to_lifecycle_event(process_event, self._state)
            self._events.append(event["stored"])
            callback = self._options.get("onEvent")
            if callable(callback):
                try:
                    callback(event["observed"])
                except Exception:  # noqa: BLE001
                    pass
            if callable(upstream_process):
                try:
                    upstream_process(process_event)
                except Exception:  # noqa: BLE001
                    pass

        try:
            call_options = {
                **super_options,
                "executorAdapter": self._options.get("executorAdapter"),
                "onExecutorStart": on_executor_start,
                "onProcessEvent": on_process_event,
            }
            outcome = self._supervise(self._input, call_options)
            raw_result = await outcome if inspect.isawaitable(outcome) else outcome
            result = apply_supervisor_completion_decision(self._input, raw_result)
            self._events.append({"event": "SUPERVISOR_COMPLETION_EVALUATED", "state": self._state,
                                 "at": _now_ms(), "detail": result["supervisorCompletion"]})
            self._emit(self._events[-1])
            self._transition(STATE["COMPLETED"])
            return {**result, "supervisorLifecycle": self.snapshot()}
        except Exception as error:  # noqa: BLE001 - the source records the failure, then rethrows
            self._transition(STATE["FAILED"], _message(error))
            raise

    # -- helpers -----------------------------------------------------------------------------------------------------
    async def _call(self, target: Any, name: str, payload: dict) -> Any:
        method = target.get(name) if isinstance(target, dict) else getattr(target, name, None)
        return await self._call_fn(method, payload)

    async def _call_fn(self, fn: Callable[..., Any], payload: dict) -> Any:
        outcome = fn(payload)
        return await outcome if inspect.isawaitable(outcome) else outcome


def is_nullish_value(value: Any) -> bool:
    return value is None or value is UNDEFINED


def _js_str(value: Any) -> str:
    from .js_values import js_string
    return js_string(value)


def create_supervisor_session(input_: Any, options: Optional[dict] = None) -> SupervisorSession:
    return SupervisorSession(input_, options)
