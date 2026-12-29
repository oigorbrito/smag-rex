"""OpenHands runtime adapter: wires the bridge, the capability boundary and the MCP loopback behind the embedded contract.

Ported from smag-governance/src/openhands-runtime-adapter.mjs (``createOpenHandsRuntimeAdapter``).

Declared divergences (ADR-0015):

* Concurrent execute. The source checks for an active execution, then awaits the loopback server before it records
  the active one, so a second execute started inside that window also runs (two servers, last writer wins). The port
  has no await between the check and the claim, so the second call is rejected.
* Pre-aborted external signal. The source never reads the caller's signal at start; an already-aborted signal starts
  a full run. The port aborts the controller before the bridge runs, so the bridge returns CANCELLED.

The Agent Server variant (``createOpenHandsAgentServerRuntimeAdapter``) is ported separately: its loopback-only check
is ``assert_loopback_agent_server``, below.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from .capability_boundary import AbortSignal, CapabilityBoundary
from .executor_contract import EmbeddedRuntimeAdapter, _maybe_await, _member
from .openhands_mcp_loopback import create_smag_mcp_loopback_server
from .openhands_agent_server_bridge import OpenHandsAgentServerBridge
from .openhands_runtime_spec import OPENHANDS_PACKAGES

ACTIVE_MESSAGE = "OpenHands runtime already has an active SMAG staging execution"
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def create_openhands_runtime_adapter(
    *,
    version: str = "UNPINNED",
    provider: Any = None,
    model: Any = None,
    create_bridge: Optional[Callable[[dict], Any]] = None,
    boundary_environment: Optional[dict] = None,
    sensitive_environment_keys: Optional[list] = None,
    max_mutations: int = 24,
    mcp_max_body_bytes: Optional[int] = None,
) -> EmbeddedRuntimeAdapter:
    if not callable(create_bridge):
        raise TypeError("OpenHands adapter requires createBridge")

    definition = {
        "identity": {
            "id": "openhands",
            "name": "OpenHands V1",
            "version": version,
            "provider": provider,
            "model": model,
        },
        "provider": provider,
        "model": model,
        "capabilities": {
            "kind": "smag-mcp-loopback",
            "hostShell": False,
            "directFilesystem": False,
            "directNetwork": False,
        },
    }

    async def create_runtime(context: dict) -> "_OpenHandsRuntime":
        bridge = await _maybe_await(create_bridge({
            "identity": context["identity"],
            "provider": context["provider"],
            "model": context["model"],
        }))
        _validate_bridge(bridge)
        return _OpenHandsRuntime(
            bridge=bridge,
            boundary_environment=boundary_environment or {},
            sensitive_environment_keys=list(sensitive_environment_keys or []),
            max_mutations=max_mutations,
            mcp_max_body_bytes=mcp_max_body_bytes,
        )

    definition["createRuntime"] = create_runtime
    return EmbeddedRuntimeAdapter(definition)


class _OpenHandsRuntime:
    def __init__(
        self,
        *,
        bridge: Any,
        boundary_environment: dict,
        sensitive_environment_keys: list,
        max_mutations: int,
        mcp_max_body_bytes: Optional[int],
    ) -> None:
        self._bridge = bridge
        self._boundary_environment = boundary_environment
        self._sensitive_environment_keys = sensitive_environment_keys
        self._max_mutations = max_mutations
        self._mcp_max_body_bytes = mcp_max_body_bytes
        self._active: Optional[dict] = None

    async def build(self, input: Optional[dict] = None) -> None:
        hook = _member(self._bridge, "build")
        if callable(hook):
            await _maybe_await(hook(dict(input or {})))

    async def readiness(self, input: Optional[dict] = None) -> dict:
        hook = _member(self._bridge, "readiness")
        result = await _maybe_await(hook()) if callable(hook) else None
        return result if result is not None else {"status": "READY"}

    async def execute(self, input: Optional[dict] = None) -> dict:
        input = dict(input or {})
        cwd = input.get("cwd")
        if not isinstance(cwd, str) or not cwd.strip():
            raise TypeError("OpenHands execution requires SMAG staging cwd")
        if self._active is not None:
            raise RuntimeError(ACTIVE_MESSAGE)
        external = input.get("signal")
        # Divergence (ADR-0015): a caller signal without a listener API is refused, not silently ignored (the source's
        # optional addEventListener call would drop the abort and the run could never be cancelled from outside).
        if external is not None and not (hasattr(external, "add_listener") and hasattr(external, "remove_listener")):
            raise TypeError("OpenHands execute signal must support add_listener and remove_listener")

        # Synchronous from the check to the claim: no await in between (ADR-0015).
        boundary = CapabilityBoundary(
            cwd,
            policy=_nullish(input.get("policy"), {}),
            network="deny",
            environment=self._boundary_environment,
            sensitive_environment_keys=self._sensitive_environment_keys,
        )
        harness = input.get("harness")
        limits = harness.get("limits") if isinstance(harness, dict) else None
        requested = limits.get("maxMutations") if isinstance(limits, dict) else None
        server_options: dict = {"boundary": boundary, "max_mutations": _nullish(requested, self._max_mutations)}
        if self._mcp_max_body_bytes is not None:
            server_options["max_body_bytes"] = self._mcp_max_body_bytes
        server = create_smag_mcp_loopback_server(**server_options)

        loop = asyncio.get_running_loop()
        controller = AbortSignal()
        cancelled: asyncio.Future = loop.create_future()
        state = {"server": server, "controller": controller, "cancelRequested": False, "cancelled": cancelled}
        self._active = state

        external_abort: Optional[Callable[[Any], None]] = None

        def abort_from(signal_obj: Any) -> None:
            reason = getattr(signal_obj, "reason", None)
            controller.abort(reason if reason is not None else "cancelled")

        try:
            # Divergence (ADR-0015): an already-aborted caller signal is honoured before the bridge starts.
            if external is not None and getattr(external, "aborted", False):
                abort_from(external)
            if external is not None:
                external_abort = lambda _reason=None: abort_from(external)  # noqa: E731
                external.add_listener(external_abort)

            mcp_config = {"smag": server.get_client_config()}

            def completion_probe() -> dict:
                trajectory = server.snapshot_trajectory()
                events = trajectory.get("events") if isinstance(trajectory, dict) else None
                complete = isinstance(events, list) and any(
                    isinstance(event, dict) and event.get("kind") == "terminal" and event.get("command") == "smag-submit"
                    for event in events
                )
                return {"complete": complete, "trajectory": trajectory}

            bridge_run = asyncio.ensure_future(_maybe_await(self._bridge.execute(
                task=input.get("task"),
                mcp_config=mcp_config,
                harness=input.get("harness"),
                signal=controller,
                on_event=input.get("onEvent"),
                completion_probe=completion_probe,
            )))
            # A bridge that ignores cancellation must not log an unretrieved exception after CANCELLED is settled.
            bridge_run.add_done_callback(_consume_result)

            await asyncio.wait({bridge_run, cancelled}, return_when=asyncio.FIRST_COMPLETED)
            outcome = cancelled.result() if cancelled.done() else bridge_run.result()

            return _normalize_outcome(outcome, server.snapshot_trajectory(), server.snapshot_diagnostics())
        finally:
            if external is not None and external_abort is not None:
                external.remove_listener(external_abort)
            if self._active is state:
                self._active = None
            server.close()

    def cancel(self, reason: Any = "cancelled") -> dict:
        state = self._active
        if state is None:
            return {"status": "CANCEL_UNSUPPORTED", "reason": reason}
        state["cancelRequested"] = True
        if not state["controller"].aborted:
            state["controller"].abort(reason)
        cancel_hook = _member(self._bridge, "cancel")
        if callable(cancel_hook):
            cancel_hook(reason)
        if not state["cancelled"].done():
            state["cancelled"].set_result(_settled("cancelled"))
        return {"status": "CANCEL_REQUESTED", "reason": reason}

    async def dispose(self) -> None:
        state = self._active
        if state is not None:
            state["cancelRequested"] = True
            if not state["controller"].aborted:
                state["controller"].abort("disposed")

        # Give the bridge the first chance to interrupt its conversation while the MCP endpoint is still up.
        dispose_hook = _member(self._bridge, "dispose")
        if callable(dispose_hook):
            await _maybe_await(dispose_hook())

        if state is not None:
            if not state["cancelled"].done():
                state["cancelled"].set_result(_settled("disposed"))
        if self._active is state:
            self._active = None
        if state is not None:
            state["server"].close()


def _settled(kind: str) -> dict:
    return {"status": "CANCELLED", "kind": kind, "usage": None, "cost": "UNKNOWN_COST"}


def _consume_result(task: "asyncio.Future") -> None:
    if not task.cancelled():
        task.exception()


def _nullish(value: Any, default: Any) -> Any:
    return default if value is None else value


def _validate_bridge(bridge: Any) -> None:
    if bridge is None or isinstance(bridge, (str, bytes, int, float, bool, list, tuple)) or inspect.isfunction(bridge):
        raise TypeError("OpenHands bridge must be an object")
    if not callable(_member(bridge, "execute")):
        raise TypeError("OpenHands bridge must implement execute")


def _normalize_outcome(outcome: Any, trajectory: Any, diagnostics: Any) -> dict:
    if not isinstance(outcome, dict):
        raise TypeError("OpenHands bridge outcome is required")

    events = trajectory.get("events") if isinstance(trajectory, dict) else None
    events = events if isinstance(events, list) else []
    submitted = any(
        isinstance(event, dict) and event.get("kind") == "terminal" and event.get("command") == "smag-submit"
        for event in events
    )

    status = outcome.get("status")
    if status is None:
        if outcome.get("cancelled"):
            status = "CANCELLED"
        elif outcome.get("timeout"):
            status = "TIMEOUT"
        elif outcome.get("ok") is True:
            status = "PASS"
        else:
            status = "FAILED"
    if status == "PASS" and not submitted:
        status = "FAILED"

    return {
        **outcome,
        "status": status,
        "usage": _nullish(outcome.get("usage"), None),
        "cost": _nullish(outcome.get("cost"), "UNKNOWN_COST"),
        "harnessTrajectory": trajectory if trajectory is not None else None,
        "mcpDiagnostics": diagnostics if diagnostics is not None else None,
        "smagSubmitObserved": submitted,
    }


def assert_loopback_agent_server(value: Any) -> None:
    """Refuse a non-loopback Agent Server (B1 loopback MCP mode; same messages as the source)."""
    if not isinstance(value, str) or not value.strip():
        raise TypeError("OpenHands Agent Server runtime requires agentServerUrl")
    try:
        parts = urlsplit(value)
        hostname = (parts.hostname or "").lower()
        parts.port  # noqa: B018 - validates the port like WHATWG URL does
    except ValueError:
        raise TypeError("OpenHands agentServerUrl must be a valid URL")
    if not parts.scheme or not parts.netloc:
        raise TypeError("OpenHands agentServerUrl must be a valid URL")
    if hostname not in _LOOPBACK_HOSTS:
        raise RuntimeError(
            "OpenHands B1 loopback MCP mode requires a host-local Agent Server; remote/container Agent Server needs a separately qualified reachable MCP transport",
        )


def create_openhands_agent_server_runtime_adapter(
    *,
    agent_server_url: Any = None,
    version: Optional[str] = None,
    provider: Any = None,
    model: Any = None,
    session_api_key: Optional[str] = None,
    llm: Optional[dict] = None,
    fetch: Optional[Callable[..., Any]] = None,
    poll_ms: Optional[float] = None,
    timeout_ms: Optional[float] = None,
    finished_stability_ms: Optional[int] = None,
    liveness_timeout_ms: Optional[int] = None,
    agent_workspace_root: Optional[str] = None,
    cleanup_conversation: bool = True,
    **adapter_options: Any,
) -> EmbeddedRuntimeAdapter:
    """Agent Server variant: the bridge talks to a host-local Agent Server and the MCP loopback stays on this host.

    Time options are milliseconds, as in the source; they are converted to the seconds the Python bridge takes.
    The bridge is created when the runtime is prepared, not here (as in the source).
    """
    assert_loopback_agent_server(agent_server_url)
    resolved_version = version if version is not None else OPENHANDS_PACKAGES["openhands-agent-server"]
    resolved_model = model
    if resolved_model is None and isinstance(llm, dict):
        resolved_model = llm.get("model")

    def create_bridge(_context: dict) -> OpenHandsAgentServerBridge:
        kwargs: dict = {
            "base_url": agent_server_url,
            "llm": llm,
            "session_api_key": session_api_key,
            "cleanup_conversation": cleanup_conversation,
        }
        if fetch is not None:
            kwargs["fetch"] = fetch
        if poll_ms is not None:
            kwargs["poll_s"] = poll_ms / 1000
        if timeout_ms is not None:
            kwargs["timeout_s"] = timeout_ms / 1000
        if finished_stability_ms is not None:
            kwargs["finished_stability_ms"] = finished_stability_ms
        if liveness_timeout_ms is not None:
            kwargs["liveness_timeout_ms"] = liveness_timeout_ms
        if agent_workspace_root is not None:
            kwargs["workspace_root"] = agent_workspace_root
        return OpenHandsAgentServerBridge(**kwargs)

    return create_openhands_runtime_adapter(
        **adapter_options,
        version=resolved_version,
        provider=provider,
        model=resolved_model,
        create_bridge=create_bridge,
    )
