"""SWE-agent runtime adapter: composes the SWE-agent bridge into the executor contract.

Port of the donor's ``swe-agent-runtime-adapter.mjs`` (``createSweAgentRuntimeAdapter``). The bridge itself
(``swe_agent_host.SweAgentHost``) runs the agent; this adapter (1) builds a policy-filtered workspace snapshot,
(2) validates the bridge outcome and its trajectory (observe, mutate, re-observe, submit), (3) parses the submitted
unified patch and applies it through the SMAG capability boundary. The bridge never writes to the host.

Governance fields returned by the bridge (``finalDecision``, ``approval``, ``promotion``, ``acceptance``) are refused.
"""

from __future__ import annotations

import asyncio
import posixpath
import re
from typing import Any, Callable, Mapping, Optional

from .capability_boundary import create_smag_capability_boundary
from .executor_contract import EmbeddedRuntimeAdapter
from .mini_swe_command_broker import js_trim
from .swe_agent_host import SweAgentHost

FORBIDDEN_BRIDGE_FIELDS = ("finalDecision", "approval", "promotion", "acceptance")
TRAJECTORY_CALLS = ("smag_view", "smag_replace", "submit")

_DIFF_HEADER = re.compile(r"^diff --git a/(.+) b/(.+)$")
_HUNK_HEADER = re.compile(r"^@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@")


def create_swe_agent_runtime_adapter(
    *,
    create_bridge: Callable[[Mapping[str, Any]], Any],
    version: str = "1.1.0",
    provider: Optional[str] = "ollama",
    model: Optional[str] = None,
) -> EmbeddedRuntimeAdapter:
    if not callable(create_bridge):
        raise TypeError("SWE-agent adapter requires createBridge")

    async def create_runtime(context: Mapping[str, Any]) -> "_SweAgentRuntime":
        bridge = await _maybe_await(
            create_bridge(
                {"identity": context["identity"], "provider": context.get("provider"), "model": context.get("model")}
            )
        )
        _validate_bridge(bridge)
        return _SweAgentRuntime(bridge)

    return EmbeddedRuntimeAdapter(
        {
            "identity": {"id": "swe-agent", "name": "SWE-agent", "version": version, "provider": provider, "model": model},
            "provider": provider,
            "model": model,
            "capabilities": {
                "kind": "patch-proposal",
                "hostShell": False,
                "directFilesystem": False,
                "directNetwork": False,
                "hostMutation": "smag-applied-patch-only",
            },
            "createRuntime": create_runtime,
        }
    )


class _SweAgentRuntime:
    def __init__(self, bridge: Any) -> None:
        self._bridge = bridge

    async def build(self, input_: Mapping[str, Any] | None = None) -> None:
        hook = getattr(self._bridge, "build", None)
        if callable(hook):
            await _maybe_await(hook(dict(input_ or {})))

    async def readiness(self, input_: Mapping[str, Any] | None = None) -> dict:
        hook = getattr(self._bridge, "readiness", None)
        result = await _maybe_await(hook(dict(input_ or {}))) if callable(hook) else None
        return result if result is not None else {"status": "READY"}

    async def execute(self, input_: Mapping[str, Any] | None = None) -> dict:
        input_ = dict(input_ or {})
        cwd = input_.get("cwd")
        if not isinstance(cwd, str) or not cwd.strip():
            raise TypeError("SWE-agent execution requires SMAG staging cwd")

        policy = input_.get("policy")
        boundary = create_smag_capability_boundary(cwd, policy=policy if policy is not None else {}, network="deny")
        snapshot = await _build_workspace_snapshot(boundary, input_.get("harness"))

        outcome = await _maybe_await(
            self._bridge.execute(
                {
                    "task": input_.get("task"),
                    "harness": input_.get("harness"),
                    "workspaceSnapshot": snapshot,
                    "signal": input_.get("signal"),
                    "onEvent": input_.get("onEvent"),
                }
            )
        )
        _validate_bridge_outcome(outcome)

        if outcome.get("exitStatus") != "submitted":
            facts = _runtime_facts(outcome)
            exit_status = outcome["exitStatus"]
            status = "CANCELLED" if exit_status == "cancelled" else "TIMEOUT" if exit_status == "timeout" else "FAILED"
            trajectory = outcome.get("trajectory")
            actions = trajectory.get("actions") if isinstance(trajectory, Mapping) else None
            # Diagnostics keep the raw action text; only validation reduces it to a tool name.
            trajectory_actions = [_raw_action(entry) for entry in actions] if isinstance(actions, list) else []
            error = outcome.get("error")
            return {
                **facts,
                "status": status,
                "diagnostics": {
                    "exitStatus": exit_status,
                    "toolCalls": facts["toolCalls"],
                    "trajectoryActions": trajectory_actions,
                },
                "error": error if error is not None else f"SWE-agent donor ended with exitStatus={exit_status}",
            }

        _validate_trajectory(outcome)
        files = parse_unified_patch(outcome["patch"])
        if not files:
            raise ValueError("SWE-agent submitted an empty patch")

        prepared = []
        for file in files:
            before = await boundary.read_file(file["path"])
            prepared.append({"path": file["path"], "content": apply_hunks(before["content"], file["hunks"], file["path"])})
        for item in prepared:
            await boundary.write_file(item["path"], item["content"])

        return {
            **_runtime_facts(outcome),
            "status": "PASS",
            "proposedPatch": outcome["patch"],
            "appliedFiles": [file["path"] for file in files],
        }

    def cancel(self, reason: Any = "cancelled") -> Any:
        hook = getattr(self._bridge, "cancel", None)
        return hook(reason) if callable(hook) else None

    async def dispose(self) -> None:
        hook = getattr(self._bridge, "dispose", None)
        if callable(hook):
            await _maybe_await(hook())


def parse_unified_patch(patch: Any) -> list:
    text = "" if patch is None else str(patch)
    lines = text.replace("\r\n", "\n").split("\n")
    files: list = []
    current: Optional[dict] = None
    hunk: Optional[dict] = None

    for line in lines:
        if line.startswith("diff --git "):
            match = _DIFF_HEADER.match(line)
            if not match or match.group(1) != match.group(2):
                raise ValueError("SWE-agent patch rename/copy is not authorized")
            current = {"path": _normalize_patch_path(match.group(2)), "hunks": []}
            files.append(current)
            hunk = None
            continue
        if current is None:
            continue
        if line.startswith(("--- ", "+++ ", "index ")):
            continue
        if line.startswith("@@ "):
            match = _HUNK_HEADER.match(line)
            if not match:
                raise ValueError("unsupported unified patch hunk")
            hunk = {
                "oldStart": int(match.group(1)),
                "oldCount": int(match.group(2) if match.group(2) is not None else "1"),
                "newStart": int(match.group(3)),
                "newCount": int(match.group(4) if match.group(4) is not None else "1"),
                "lines": [],
            }
            current["hunks"].append(hunk)
            continue
        if hunk is not None and line[:1] in (" ", "+", "-") and line != "":
            hunk["lines"].append(line)

    if any(len(file["hunks"]) == 0 for file in files):
        raise ValueError("SWE-agent patch file has no hunks")
    return files


def apply_hunks(content: str, hunks: list, filename: str) -> str:
    source = str(content).replace("\r\n", "\n").split("\n")
    output: list = []
    source_index = 0

    for hunk in hunks:
        target_index = hunk["oldStart"] - 1
        if target_index < source_index:
            raise ValueError(f"overlapping SWE-agent patch hunks: {filename}")
        output.extend(source[source_index:target_index])
        source_index = target_index
        consumed = 0
        produced = 0
        for line in hunk["lines"]:
            marker = line[0]
            text = line[1:]
            if marker == " ":
                if _at(source, source_index) != text:
                    raise ValueError(f"SWE-agent patch context mismatch: {filename}")
                output.append(text)
                source_index += 1
                consumed += 1
                produced += 1
            elif marker == "-":
                if _at(source, source_index) != text:
                    raise ValueError(f"SWE-agent patch removal mismatch: {filename}")
                source_index += 1
                consumed += 1
            elif marker == "+":
                output.append(text)
                produced += 1
        if consumed != hunk["oldCount"] or produced != hunk["newCount"]:
            raise ValueError(f"SWE-agent patch hunk count mismatch: {filename}")

    output.extend(source[source_index:])
    return "\n".join(output)


def _at(values: list, index: int) -> Any:
    # JavaScript reads past the end as undefined, which never equals a line of text.
    return values[index] if 0 <= index < len(values) else None


def _normalize_patch_path(value: Any) -> str:
    normalized = str(value).replace("\\", "/")
    if (
        not normalized
        or normalized.startswith("/")
        or "../" in normalized
        or re.match(r"^[A-Za-z]:/", normalized)
    ):
        raise ValueError(f"SWE-agent patch path escapes staging workspace: {value}")
    if _posix_normalize(normalized) != normalized:
        raise ValueError(f"SWE-agent patch path is not normalized: {value}")
    return normalized


def _posix_normalize(path: str) -> str:
    # Node's path.posix.normalize keeps a trailing slash; posixpath.normpath drops it.
    result = posixpath.normpath(path)
    if path.endswith("/") and not result.endswith("/") and result != ".":
        result += "/"
    return result


def _validate_bridge(bridge: Any) -> None:
    if bridge is None or not callable(getattr(bridge, "execute", None)):
        raise TypeError("SWE-agent bridge must implement execute")


def _validate_bridge_outcome(outcome: Any) -> None:
    # Donor: typeof outcome === "object" also accepts arrays; an array has no exitStatus.
    if outcome is None or not isinstance(outcome, (Mapping, list)):
        raise TypeError("SWE-agent bridge outcome is required")
    if isinstance(outcome, list):
        raise TypeError("SWE-agent bridge outcome requires exitStatus")
    for forbidden in FORBIDDEN_BRIDGE_FIELDS:
        if forbidden in outcome:
            raise ValueError(f"SWE-agent bridge returned forbidden governance field: {forbidden}")
    if not isinstance(outcome.get("exitStatus"), str):
        raise TypeError("SWE-agent bridge outcome requires exitStatus")
    if outcome["exitStatus"] == "submitted" and not isinstance(outcome.get("patch"), str):
        raise TypeError("SWE-agent submitted outcome requires patch")


def _raw_action(entry: Any) -> str:
    # Donor: typeof entry === "string" ? entry : String(entry?.action ?? "")
    if isinstance(entry, str):
        return entry
    if isinstance(entry, Mapping) and entry.get("action") is not None:
        return str(entry["action"])
    return ""


def _action_name(entry: Any) -> str:
    parts = js_trim(_raw_action(entry)).split(None, 1)
    return parts[0] if parts else ""


def _validate_trajectory(outcome: Mapping[str, Any]) -> None:
    tool_calls = outcome.get("toolCalls")
    history = [name for name in tool_calls if isinstance(name, str)] if isinstance(tool_calls, list) else []
    trajectory = outcome.get("trajectory")
    actions = trajectory.get("actions") if isinstance(trajectory, Mapping) else None
    action_calls = (
        [name for name in (_action_name(e) for e in actions) if name in ("smag_view", "smag_replace", "submit")]
        if isinstance(actions, list)
        else []
    )
    if not _has_required_sequence(history) and not _has_required_sequence(action_calls):
        raise ValueError(
            "SWE-agent trajectory does not satisfy observe-mutate-reobserve-submit"
            f" (history={_json(history)}, actions={_json(action_calls)})"
        )


def _index_of(calls: list, value: str, start: int = 0) -> int:
    # JavaScript indexOf: first occurrence at or after start, or -1.
    for index in range(max(start, 0), len(calls)):
        if calls[index] == value:
            return index
    return -1


def _has_required_sequence(calls: list) -> bool:
    first_read = _index_of(calls, "smag_view")
    mutation = _index_of(calls, "smag_replace")
    second_read = _index_of(calls, "smag_view", first_read + 1)
    submit = _index_of(calls, "submit")
    return first_read >= 0 and mutation > first_read and second_read > mutation and submit > second_read


async def _build_workspace_snapshot(boundary: Any, harness: Any) -> dict:
    repository = harness.get("repository") if isinstance(harness, Mapping) else None
    selected = repository.get("selectedFiles") if isinstance(repository, Mapping) else None
    selected = selected if isinstance(selected, list) else []
    if not selected:
        raise ValueError("SWE-agent adapter requires a non-empty policy-filtered harness snapshot")

    files = []
    for entry in selected:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("path"), str) or not entry["path"].strip():
            continue
        observed = await boundary.read_file(entry["path"])
        files.append({"path": entry["path"], "content": observed["content"]})
    if not files:
        raise ValueError("SWE-agent adapter snapshot contains no readable files")
    return {"files": files}


def _runtime_facts(outcome: Mapping[str, Any]) -> dict:
    tool_calls = outcome.get("toolCalls")
    usage = outcome.get("usage")
    cost = outcome.get("cost")
    return {
        "exitStatus": outcome.get("exitStatus"),
        "trajectory": outcome.get("trajectory"),
        "toolCalls": list(tool_calls) if isinstance(tool_calls, list) else [],
        "usage": usage if usage is not None else None,
        "cost": cost if cost is not None else "UNKNOWN_COST",
    }


async def _maybe_await(value: Any) -> Any:
    if hasattr(value, "__await__"):
        return await value
    return value


def _json(value: Any) -> str:
    import json

    return json.dumps(value, separators=(",", ":"))


def create_swe_agent_host_runtime_adapter(*, model: Optional[str] = None, version: str = "1.1.0", **host_options: Any) -> EmbeddedRuntimeAdapter:
    """SWE-agent adapter bound to the process host (``SweAgentHost``). ``host_options`` go to the host unchanged
    (python, source_root, spawn, run, env, api_base, ...). ``model`` is required by the host, not by the adapter."""

    def create_bridge(context: Mapping[str, Any]) -> "_SweAgentHostBridge":
        return _SweAgentHostBridge(SweAgentHost(model=context.get("model") or model, **host_options))

    return create_swe_agent_runtime_adapter(
        create_bridge=create_bridge, version=version, provider="ollama", model=model
    )


class _SweAgentHostBridge:
    """Maps the adapter's dict contract onto ``SweAgentHost``'s keyword methods.

    The host blocks while the entry point runs, so execute and readiness run in a worker thread. That keeps the event
    loop free to call cancel(), which only sets a flag the host polls while it waits.
    """

    def __init__(self, host: SweAgentHost) -> None:
        self._host = host

    async def readiness(self, input_: Optional[Mapping[str, Any]] = None) -> dict:
        return await asyncio.to_thread(self._host.readiness)

    async def execute(self, input_: Mapping[str, Any]) -> dict:
        return await asyncio.to_thread(
            self._host.execute,
            task=input_.get("task"),
            workspace_snapshot=input_.get("workspaceSnapshot"),
            signal=input_.get("signal"),
        )

    def cancel(self, reason: Any = "cancelled") -> None:
        self._host.cancel()


def swe_agent_host_bridge(options: Mapping[str, Any]) -> "_SweAgentHostBridge":
    """Donor createSweAgentProcessBridge, dict options in, bridge out. Keys follow the donor: python, version, model,
    apiBase, callLimit, processTimeoutMs, sourceRoot. Absent keys take the host defaults (ADR-0039)."""
    host_options: dict = {}
    key_map = {"python": "python", "version": "version", "apiBase": "api_base", "callLimit": "call_limit",
               "processTimeoutMs": "process_timeout_ms", "sourceRoot": "source_root"}
    for donor_key, host_key in key_map.items():
        if options.get(donor_key) is not None:
            host_options[host_key] = options[donor_key]
    return _SweAgentHostBridge(SweAgentHost(model=options.get("model"), **host_options))
