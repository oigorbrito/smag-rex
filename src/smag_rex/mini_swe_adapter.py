"""mini-SWE runtime adapter: composes the mini-SWE bridge, the SMAG command broker and the trajectory guard.

Port of the donor's ``mini-swe-runtime-adapter.mjs``: ``createMiniSweRuntimeAdapter`` (the embedded adapter),
``createMiniSweProcessRuntimeAdapter`` (binds the process bridge, ``mini_swe_host.MiniSweHost``) and
``createGovernedMiniSweRuntimeAdapter`` (chooses the command broker).

The bridge never runs host commands. Each action it requests goes through ``execute_action``, which checks the action,
checks the harness trajectory (observe before mutate, re-observe before submit, mutation limit), and calls the
SMAG-owned command broker with the active staging workspace.

Port notes:
- ``normalize_mini_swe_outcome`` spreads the bridge outcome as the donor does, so a null outcome is still normalised
  (to FAILED) instead of raising. Covered by the ``null-outcome-still-normalised`` row.
- ``createGovernedMiniSweRuntimeAdapter``'s restricted broker is a closure in the donor and is not exported. The port
  mirrors it (``_restricted_command_broker``); its execution path is tested in Python only, not against donor output.
"""

from __future__ import annotations

import inspect
from typing import Any, Callable, Mapping, Optional

from .capability_boundary import create_smag_capability_boundary
from .executor_contract import EmbeddedRuntimeAdapter
from .executor_harness import create_harness_trajectory_guard
from .mini_swe_command_broker import create_isolated_mini_swe_command_broker, create_mini_swe_command_broker
from .mini_swe_host import MiniSweHost

DEFAULT_MAX_MUTATIONS = 24


def create_mini_swe_runtime_adapter(
    *,
    version: str = "UNPINNED",
    provider: Optional[str] = None,
    model: Optional[str] = None,
    create_bridge: Callable[[Mapping[str, Any]], Any],
    command_broker: Callable[[dict], Any],
) -> EmbeddedRuntimeAdapter:
    if not callable(create_bridge):
        raise TypeError("mini-swe adapter requires createBridge")
    if not callable(command_broker):
        raise TypeError("mini-swe adapter requires SMAG-owned commandBroker")

    async def create_runtime(context: Mapping[str, Any]) -> "_MiniSweRuntime":
        state = _ActiveState()

        async def execute_action(action: Any, context_: Optional[Mapping[str, Any]] = None) -> Any:
            ctx = context_ or {}
            _validate_action(action)
            if state.workspace is None:
                raise RuntimeError("mini-swe action requested outside an active SMAG staging execution")
            if state.guard is not None:
                state.guard.before_action(action)
            result = await _maybe_await(
                command_broker(
                    {
                        "command": action["command"],
                        "workspaceRoot": state.workspace,
                        "cwd": ".",
                        "timeoutMs": ctx.get("timeoutMs"),
                        "signal": ctx.get("signal"),
                        "policy": state.policy,
                    }
                )
            )
            if state.guard is not None:
                state.guard.after_action(action, result)
            return result

        bridge = await _maybe_await(
            create_bridge(
                {
                    "identity": context["identity"],
                    "provider": context.get("provider"),
                    "model": context.get("model"),
                    "executeAction": execute_action,
                }
            )
        )
        _validate_bridge(bridge)
        return _MiniSweRuntime(bridge, state)

    return EmbeddedRuntimeAdapter(
        {
            "identity": {"id": "mini-swe", "name": "mini-SWE-agent", "version": version, "provider": provider, "model": model},
            "provider": provider,
            "model": model,
            "capabilities": {"kind": "smag-command-broker", "hostShell": False, "directFilesystem": False, "directNetwork": False},
            "createRuntime": create_runtime,
        }
    )


class _ActiveState:
    def __init__(self) -> None:
        self.workspace: Optional[str] = None
        self.policy: Any = None
        self.guard: Any = None


class _MiniSweRuntime:
    def __init__(self, bridge: Any, state: _ActiveState) -> None:
        self._bridge = bridge
        self._state = state

    async def build(self, input_: Optional[Mapping[str, Any]] = None) -> None:
        hook = getattr(self._bridge, "build", None)
        if callable(hook):
            await _maybe_await(hook(dict(input_ or {})))

    async def readiness(self, input_: Optional[Mapping[str, Any]] = None) -> dict:
        hook = getattr(self._bridge, "readiness", None)
        result = await _maybe_await(hook(dict(input_ or {}))) if callable(hook) else None
        return result if result is not None else {"status": "READY"}

    async def execute(self, input_: Optional[Mapping[str, Any]] = None) -> dict:
        input_ = dict(input_ or {})
        cwd = input_.get("cwd")
        if not isinstance(cwd, str) or not cwd.strip():
            raise TypeError("mini-swe execution requires SMAG staging cwd")
        if self._state.workspace is not None:
            raise RuntimeError("mini-swe runtime already has an active staging workspace")

        harness = input_.get("harness")
        limits = harness.get("limits") if isinstance(harness, Mapping) else None
        max_mutations = limits.get("maxMutations") if isinstance(limits, Mapping) else None
        policy = input_.get("policy")

        self._state.workspace = cwd
        self._state.policy = policy if policy is not None else {}
        self._state.guard = create_harness_trajectory_guard(
            {
                "requireObservationBeforeMutation": True,
                "maxMutations": max_mutations if max_mutations is not None else DEFAULT_MAX_MUTATIONS,
            }
        )
        try:
            outcome = await _maybe_await(
                self._bridge.execute(
                    {
                        "task": input_.get("task"),
                        "harness": harness,
                        "signal": input_.get("signal"),
                        "onEvent": input_.get("onEvent"),
                    }
                )
            )
            spread = dict(outcome) if isinstance(outcome, Mapping) else {}
            spread["harnessTrajectory"] = self._state.guard.snapshot()
            return normalize_mini_swe_outcome(spread)
        finally:
            self._state.workspace = None
            self._state.policy = None
            self._state.guard = None

    def cancel(self, reason: Any = "cancelled") -> Any:
        hook = getattr(self._bridge, "cancel", None)
        return hook(reason) if callable(hook) else None

    async def dispose(self) -> None:
        hook = getattr(self._bridge, "dispose", None)
        if callable(hook):
            await _maybe_await(hook())


def normalize_mini_swe_outcome(outcome: Mapping[str, Any]) -> dict:
    status = outcome.get("status")
    if status is None:
        exit_status = outcome.get("exitStatus")
        status = (
            "PASS" if exit_status == "Submitted"
            else "CANCELLED" if exit_status == "Cancelled"
            else "TIMEOUT" if exit_status == "Timeout"
            else "FAILED"
        )
    usage = outcome.get("usage")
    cost = outcome.get("cost")
    return {**outcome, "status": status, "usage": usage if usage is not None else None,
            "cost": cost if cost is not None else "UNKNOWN_COST"}


def create_mini_swe_process_runtime_adapter(
    *,
    version: str = "UNPINNED",
    provider: Optional[str] = None,
    model: Optional[str] = None,
    command_broker: Callable[[dict], Any],
    python: Optional[str] = None,
    bridge_path: Optional[str] = None,
    environment: Optional[Mapping[str, str]] = None,
    provider_environment_keys: Optional[list] = None,
    agent_mode: str = "restricted",
    allowed_commands: Optional[list] = None,
    model_config: Optional[Mapping[str, Any]] = None,
) -> EmbeddedRuntimeAdapter:
    def create_bridge(context: Mapping[str, Any]) -> "_ProcessBridge":
        host = MiniSweHost(
            model=context.get("model"),
            execute_action=context["executeAction"],
            python=python or "python3",
            bridge_path=bridge_path,
            environment=environment,
            provider_environment_keys=list(provider_environment_keys or []),
            agent_mode=agent_mode,
            allowed_commands=list(allowed_commands or []),
            model_config=dict(model_config or {}),
        )
        return _ProcessBridge(host)

    return create_mini_swe_runtime_adapter(
        version=version, provider=provider, model=model, create_bridge=create_bridge, command_broker=command_broker
    )


def create_governed_mini_swe_runtime_adapter(
    *,
    allowed_commands: Optional[list] = None,
    command_timeout_ms: float = 30000,
    boundary_environment: Optional[Mapping[str, str]] = None,
    sensitive_environment_keys: Optional[list] = None,
    isolated_shell_runner: Optional[Callable[..., Any]] = None,
    isolation_attestation: Any = None,
    **runtime_options: Any,
) -> EmbeddedRuntimeAdapter:
    allowed = list(allowed_commands or [])
    if isolated_shell_runner is None and allowed:
        raise RuntimeError(
            "governed restricted mini-swe is virtual-capabilities-only; subprocess commands require an attested isolated shell runner"
        )

    if isolated_shell_runner is not None:
        command_broker = create_isolated_mini_swe_command_broker(
            runner=isolated_shell_runner, attestation=isolation_attestation, max_timeout_ms=command_timeout_ms
        )
    else:
        command_broker = _restricted_command_broker(
            allowed_commands=allowed,
            command_timeout_ms=command_timeout_ms,
            boundary_environment=boundary_environment,
            sensitive_environment_keys=sensitive_environment_keys,
        )

    return create_mini_swe_process_runtime_adapter(
        **runtime_options,
        agent_mode="isolated" if isolated_shell_runner is not None else "restricted",
        allowed_commands=allowed,
        command_broker=command_broker,
    )


def _restricted_command_broker(*, allowed_commands, command_timeout_ms, boundary_environment, sensitive_environment_keys):
    async def broker(request: Mapping[str, Any]) -> Any:
        workspace_root = request.get("workspaceRoot")
        if not isinstance(workspace_root, str) or not workspace_root.strip():
            raise TypeError("restricted mini-swe broker requires active SMAG staging workspace")
        policy = request.get("policy")
        boundary = create_smag_capability_boundary(
            workspace_root,
            policy=policy if policy is not None else {},
            network="deny",
            environment=boundary_environment or {},
            sensitive_environment_keys=sensitive_environment_keys or [],
        )
        inner = create_mini_swe_command_broker(
            boundary=boundary, allowed_commands=allowed_commands, max_timeout_ms=command_timeout_ms
        )
        return await _maybe_await(inner(request))

    return broker


class _ProcessBridge:
    """Adapts the dict-based bridge contract of the adapter to MiniSweHost's keyword-based methods."""

    def __init__(self, host: MiniSweHost) -> None:
        self._host = host

    async def build(self, input_: Optional[Mapping[str, Any]] = None) -> None:
        await self._host.build()

    async def readiness(self, input_: Optional[Mapping[str, Any]] = None) -> dict:
        return await self._host.readiness()

    async def execute(self, input_: Mapping[str, Any]) -> dict:
        return await self._host.execute(
            task=input_.get("task"),
            harness=input_.get("harness"),
            signal=input_.get("signal"),
            on_event=input_.get("onEvent"),
        )

    def cancel(self, reason: Any = "cancelled") -> Any:
        return self._host.cancel()

    async def dispose(self) -> None:
        hook = getattr(self._host, "dispose", None)
        if callable(hook):
            await _maybe_await(hook())


def _validate_bridge(bridge: Any) -> None:
    if bridge is None or not isinstance(bridge, object) or isinstance(bridge, (str, bytes, int, float, bool, list)):
        raise TypeError("mini-swe bridge must be an object")
    if not callable(getattr(bridge, "execute", None)):
        raise TypeError("mini-swe bridge must implement execute")


def _validate_action(action: Any) -> None:
    if not isinstance(action, Mapping):
        raise TypeError("mini-swe action must be an object")
    command = action.get("command")
    if not isinstance(command, str) or not command.strip():
        raise TypeError("mini-swe action.command must be a non-empty string")


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value
