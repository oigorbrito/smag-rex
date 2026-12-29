"""Vendor-neutral executor contract, ported from smag-governance/src/executor-contract.mjs.

The adapter reports runtime facts only. Policy, audit, acceptance, promotion
and the final governance decision stay outside this module.

Port notes:
- Behaviour, error messages and event sequences follow the source module and
  are checked by tests/fixtures/executor_contract_parity.json.
- `structuredClone` is approximated with `copy.deepcopy`.
- Known source defect, FIXED in the port and recorded as a declared divergence
  (ADR-0005): when the caller supplies its own `signal`, the source's `cancel()`
  aborts only an internal controller, so `run` never sees the abort. The port
  aborts the caller's signal as well. See `CancelCallerSignalTests` and the
  `portDivergence` field of the parity fixture.
"""

from __future__ import annotations

import copy
from types import MappingProxyType
from typing import Any, Callable, Mapping, Optional

SMAG_EXECUTOR_CONTRACT_VERSION = "1.0"
TERMINAL_RUNTIME_STATUSES = frozenset({"PASS", "FAILED", "TIMEOUT", "CANCELLED"})
READINESS_STATUSES = frozenset({"READY", "NOT_READY", "BLOCKED"})
FORBIDDEN_EMBEDDED_FIELDS = ("finalDecision", "approval", "promotion", "acceptance")


class Signal:
    """Minimal AbortSignal stand-in."""

    def __init__(self) -> None:
        self.aborted = False
        self.reason: Any = None
        self._callbacks: list = []

    def abort(self, reason: Any = None) -> None:
        if not self.aborted:
            self.aborted = True
            self.reason = reason
            callbacks, self._callbacks = self._callbacks, []
            for callback in callbacks:
                callback()

    def on_abort(self, callback: Any) -> None:
        """Run ``callback()`` on abort (the AbortSignal ``abort`` listener); the process runner registers its kill here."""
        if not callable(callback):
            raise TypeError("on_abort requires a callable")
        if self.aborted:
            callback()
        else:
            self._callbacks.append(callback)


def normalize_identity(identity: Any) -> Mapping[str, Any]:
    if not isinstance(identity, dict):
        raise TypeError("executor identity is required")
    ident_id = identity.get("id")
    if not isinstance(ident_id, str) or not ident_id.strip():
        raise TypeError("executor identity.id is required")
    version = identity.get("version")
    if not isinstance(version, str) or not version.strip():
        raise TypeError("executor identity.version is required")
    return MappingProxyType({
        "id": ident_id,
        "name": identity.get("name") if identity.get("name") is not None else ident_id,
        "version": version,
        "provider": identity.get("provider"),
        "model": identity.get("model"),
    })


def _normalize_readiness(result: Any) -> dict:
    if not isinstance(result, dict) or not isinstance(result.get("status"), str):
        raise TypeError("readiness must return an object with status")
    if result["status"] not in READINESS_STATUSES:
        raise TypeError(f"invalid readiness status: {result['status']}")
    return dict(result)


def normalize_runtime_outcome(outcome: Any) -> dict:
    if not isinstance(outcome, dict):
        raise TypeError("runtime outcome is required")
    status = outcome.get("status")
    if status is None:
        if outcome.get("ok") is True:
            status = "PASS"
        elif outcome.get("kind") == "timeout":
            status = "TIMEOUT"
        elif outcome.get("kind") == "cancelled":
            status = "CANCELLED"
        else:
            status = "FAILED"
    if status not in TERMINAL_RUNTIME_STATUSES:
        raise TypeError(f"invalid runtime outcome status: {status}")
    result = dict(outcome)
    result["status"] = status
    result["usage"] = outcome.get("usage")
    result["cost"] = outcome.get("cost")
    return result


def _clone_runtime(runtime: Any) -> dict:
    if not isinstance(runtime, dict):
        raise TypeError("executor runtime is required")
    return copy.deepcopy(runtime)


class ProcessExecutorAdapter:
    def __init__(self, definition: Mapping[str, Any]) -> None:
        self.identity = normalize_identity(definition.get("identity"))
        self._runtime = _clone_runtime(definition.get("runtime"))
        self._run = definition.get("run")
        if not callable(self._run):
            raise TypeError("executor adapter requires run")
        self._definition = definition
        self.contractVersion = SMAG_EXECUTOR_CONTRACT_VERSION
        self._prepared = False
        self._built = False
        self._active_cancellation: Optional[Callable[[Any], None]] = None
        self._listeners: list = []

    def _emit(self, event: Mapping[str, Any]) -> None:
        for listener in list(self._listeners):
            try:
                listener(dict(event))
            except Exception:  # observers cannot change execution
                pass

    async def prepare(self, input: Optional[Mapping[str, Any]] = None) -> dict:
        if self._prepared:
            raise RuntimeError("executor adapter already prepared")
        hook = self._definition.get("prepare")
        if callable(hook):
            await _maybe_await(hook(dict(input or {})))
        self._prepared = True
        return {"status": "PREPARED", "identity": self.identity, "runtime": _clone_runtime(self._runtime)}

    async def build(self, input: Optional[Mapping[str, Any]] = None) -> dict:
        input = dict(input or {})
        if not self._prepared:
            await self.prepare(input)
        if self._built:
            raise RuntimeError("executor adapter already built")
        hook = self._definition.get("build")
        if callable(hook):
            await _maybe_await(hook(input))
        self._built = True
        return {"status": "BUILT", "identity": self.identity, "runtime": _clone_runtime(self._runtime)}

    async def readiness(self, input: Optional[Mapping[str, Any]] = None) -> dict:
        if not self._built:
            raise RuntimeError("executor adapter must be built before readiness")
        hook = self._definition.get("readiness")
        if callable(hook):
            result = await _maybe_await(hook({**dict(input or {}), "identity": self.identity, "runtime": _clone_runtime(self._runtime)}))
        else:
            result = {"status": "READY"}
        return _normalize_readiness(result)

    async def execute(self, input: Optional[Mapping[str, Any]] = None) -> dict:
        input = dict(input or {})
        if not self._built:
            raise RuntimeError("executor adapter must be built before execute")
        controller = Signal()
        signal = input.get("signal") if input.get("signal") is not None else controller
        settled = False

        def cancel_active(reason: Any = "cancelled") -> None:
            controller.abort(reason)
            # Divergence from the source (ADR-0005): the caller's signal is the one run() observes,
            # so it must be aborted too. The source aborts only the internal controller.
            if signal is not controller and callable(getattr(signal, "abort", None)):
                signal.abort(reason)
            if callable(input.get("cancel")):
                input["cancel"](reason)

        self._active_cancellation = cancel_active
        self._emit({"type": "EXECUTOR_EXECUTE_STARTED", "identity": self.identity})

        def on_event(event: Any) -> None:
            self._emit({"type": "EXECUTOR_EVENT", "identity": self.identity, "event": event})
            if callable(input.get("onEvent")):
                input["onEvent"](event)

        try:
            ctx = {**_clone_runtime(self._runtime), **input, "identity": self.identity, "signal": signal, "onEvent": on_event}
            outcome = await _maybe_await(self._run(ctx))
            normalized = normalize_runtime_outcome(outcome)
            self._emit({"type": "EXECUTOR_EXECUTE_COMPLETED", "identity": self.identity, "outcome": normalized["status"]})
            settled = True
            return normalized
        finally:
            self._active_cancellation = None
            if not settled and signal.aborted:
                self._emit({"type": "EXECUTOR_EXECUTE_CANCELLED", "identity": self.identity})

    def cancel(self, reason: Any = "cancelled") -> dict:
        if callable(self._active_cancellation):
            self._active_cancellation(reason)
        return {"status": "CANCEL_REQUESTED", "reason": reason}

    def subscribe(self, listener: Any) -> Callable[[], bool]:
        if not callable(listener):
            raise TypeError("executor event listener must be a function")
        self._listeners.append(listener)

        def unsubscribe() -> bool:
            if listener in self._listeners:
                self._listeners.remove(listener)
                return True
            return False

        return unsubscribe

    async def dispose(self) -> dict:
        if callable(self._active_cancellation):
            self._active_cancellation("disposed")
        self._active_cancellation = None
        self._listeners.clear()
        hook = self._definition.get("dispose")
        if callable(hook):
            await _maybe_await(hook())
        return {"status": "DISPOSED"}


class EmbeddedRuntimeAdapter:
    def __init__(self, definition: Mapping[str, Any]) -> None:
        self.identity = normalize_identity(definition.get("identity"))
        if not callable(definition.get("createRuntime")):
            raise TypeError("embedded adapter requires createRuntime")
        self._definition = definition
        self._runtime: Any = None
        self._built = False
        self._active = False
        self._listeners: list = []
        self.contractVersion = SMAG_EXECUTOR_CONTRACT_VERSION

    def _emit(self, event: Mapping[str, Any]) -> None:
        for listener in list(self._listeners):
            try:
                listener(dict(event))
            except Exception:
                pass

    def _provider(self) -> Any:
        return self._definition.get("provider") if self._definition.get("provider") is not None else self.identity["provider"]

    def _model(self) -> Any:
        return self._definition.get("model") if self._definition.get("model") is not None else self.identity["model"]

    async def prepare(self, input: Optional[Mapping[str, Any]] = None) -> dict:
        if self._runtime is not None:
            raise RuntimeError("embedded runtime already prepared")
        self._runtime = await _maybe_await(self._definition["createRuntime"]({
            **dict(input or {}),
            "identity": self.identity,
            "provider": self._provider(),
            "model": self._model(),
            "capabilities": self._definition.get("capabilities"),
        }))
        if self._runtime is None or isinstance(self._runtime, (str, bytes, int, float, bool)):
            raise TypeError("embedded runtime factory must return an object")
        self._emit({"type": "EMBEDDED_PREPARED", "identity": self.identity})
        return {"status": "PREPARED", "identity": self.identity}

    async def build(self, input: Optional[Mapping[str, Any]] = None) -> dict:
        input = dict(input or {})
        if self._runtime is None:
            await self.prepare(input)
        if self._built:
            raise RuntimeError("embedded runtime already built")
        hook = _member(self._runtime, "build")
        if callable(hook):
            await _maybe_await(hook(input))
        self._built = True
        self._emit({"type": "EMBEDDED_BUILT", "identity": self.identity})
        return {"status": "BUILT", "identity": self.identity}

    async def readiness(self, input: Optional[Mapping[str, Any]] = None) -> dict:
        if not self._built:
            raise RuntimeError("embedded runtime must be built before readiness")
        hook = _member(self._runtime, "readiness")
        result = await _maybe_await(hook(dict(input or {}))) if callable(hook) else {"status": "READY"}
        normalized = _normalize_readiness(result)
        self._emit({"type": "EMBEDDED_READINESS", "identity": self.identity, "status": normalized["status"]})
        return normalized

    async def execute(self, input: Optional[Mapping[str, Any]] = None) -> dict:
        input = dict(input or {})
        if not self._built:
            raise RuntimeError("embedded runtime must be built before execute")
        execute_hook = _member(self._runtime, "execute")
        if not callable(execute_hook):
            raise RuntimeError("embedded runtime does not implement execute")
        self._active = True

        def on_event(event: Any) -> None:
            self._emit({"type": "EMBEDDED_EVENT", "identity": self.identity, "event": event})
            if callable(input.get("onEvent")):
                input["onEvent"](event)

        try:
            raw = await _maybe_await(execute_hook({**input, "identity": self.identity, "provider": self._provider(), "model": self._model(), "onEvent": on_event}))
            outcome = normalize_runtime_outcome(raw)
            for forbidden in FORBIDDEN_EMBEDDED_FIELDS:
                if forbidden in outcome:
                    raise RuntimeError(f"embedded runtime returned forbidden governance field: {forbidden}")
            self._emit({"type": "EMBEDDED_COMPLETED", "identity": self.identity, "status": outcome["status"]})
            return outcome
        finally:
            self._active = False

    def cancel(self, reason: Any = "cancelled") -> dict:
        cancel_hook = _member(self._runtime, "cancel")
        if not self._active or not callable(cancel_hook):
            return {"status": "CANCEL_UNSUPPORTED", "reason": reason}
        cancel_hook(reason)
        self._emit({"type": "EMBEDDED_CANCEL_REQUESTED", "identity": self.identity, "reason": reason})
        return {"status": "CANCEL_REQUESTED", "reason": reason}

    def subscribe(self, listener: Any) -> Callable[[], bool]:
        if not callable(listener):
            raise TypeError("executor event listener must be a function")
        self._listeners.append(listener)

        def unsubscribe() -> bool:
            if listener in self._listeners:
                self._listeners.remove(listener)
                return True
            return False

        return unsubscribe

    async def dispose(self) -> dict:
        dispose_hook = _member(self._runtime, "dispose")
        if callable(dispose_hook):
            await _maybe_await(dispose_hook())
        self._runtime = None
        self._built = False
        self._active = False
        self._listeners.clear()
        return {"status": "DISPOSED"}


def _member(obj: Any, name: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


async def _maybe_await(value: Any) -> Any:
    if hasattr(value, "__await__"):
        return await value
    return value


async def run_executor_conformance_suite(create_adapter: Callable[[], Any]) -> dict:
    observations: list = []
    adapter = await _maybe_await(create_adapter())
    events: list = []
    unsubscribe = adapter.subscribe(lambda event: events.append(event))
    prepared = await adapter.prepare({"task": "conformance"})
    built = await adapter.build({"task": "conformance"})
    readiness = await adapter.readiness({"task": "conformance"})
    outcome = await adapter.execute({"task": "conformance", "onEvent": lambda event: observations.append(event)})
    disposed = await adapter.dispose()
    unsubscribe()
    return {"prepared": prepared, "built": built, "readiness": readiness, "outcome": outcome, "disposed": disposed, "events": events, "observations": observations}
