"""Codex-native isolation provider: prepares the Codex runtime and attests what the sandbox can prove.

Ported from smag-governance/src/codex-isolation.mjs.

Semantics (as in the source): ``--sandbox workspace-write`` selects the filesystem policy and
``sandbox_workspace_write.network_access=false`` controls network. Configuration alone is not evidence: a capability is
granted only when an EXECUTED or MEASURED verification record matches the platform and the active Codex version and
marks that capability PASS. Credentials are never a Codex capability here.

Path semantics for the runtime command are POSIX (``posixpath.basename``), as Node's ``path`` is on Linux.
"""

from __future__ import annotations

import posixpath
from typing import Any, Optional

_EVIDENCE_OK = ("EXECUTED", "MEASURED")


def create_codex_isolation_provider(*, platform: str, verification: Any = None) -> dict:
    async def prepare(args: dict) -> dict:
        # D-ISO-1 contract: one object, as the source's prepare({ requirement, runtime }) destructures it.
        requirement = args.get("requirement") if isinstance(args, dict) else None
        runtime = args.get("runtime") if isinstance(args, dict) else None
        if not is_codex_runtime(runtime):
            return {
                "runtime": runtime,
                "attestation": {
                    "provider": "codex-native",
                    "capabilities": _empty_capabilities(),
                    "evidenceClass": "CODE_CONFIRMED",
                    "reason": "codex-native provider requires a Codex runtime",
                },
            }

        prepared = prepare_codex_runtime(runtime, requirement)
        match = validate_verification(verification, {
            "platform": platform,
            "executorVersion": runtime.get("executorVersion"),
            "requirement": requirement,
        })
        capabilities = {
            "filesystem": requirement.get("filesystem") is True and match["filesystem"] is True,
            "network": requirement.get("network") is True and match["network"] is True,
            "credentials": False,
        }
        return {
            "runtime": prepared,
            "attestation": {
                "provider": "codex-native",
                "capabilities": capabilities,
                "evidenceClass": match["evidenceClass"] if match["verified"] else "CODE_CONFIRMED",
                "reason": match["reason"],
            },
        }

    return {"id": "codex-native", "prepare": prepare}


def prepare_codex_runtime(runtime: Any, requirement: Optional[dict] = None) -> dict:
    if not is_codex_runtime(runtime):
        raise RuntimeError("Codex runtime required")
    original_args = list(runtime.get("args")) if isinstance(runtime.get("args"), list) else []
    task_args = _strip_existing_isolation_flags(original_args)
    args = [
        "exec",
        "--sandbox",
        "workspace-write",
        "--ask-for-approval",
        "never",
        "--config",
        "sandbox_workspace_write.network_access=false",
    ]
    args.extend(task_args)
    prepared = dict(runtime)
    prepared["command"] = runtime.get("command")
    prepared["args"] = args
    prepared["executorName"] = runtime["executorName"] if runtime.get("executorName") is not None else "codex"
    prepared["isolationPreparedBy"] = "codex-native"
    return prepared


def validate_verification(verification: Any, context: dict) -> dict:
    if not isinstance(verification, dict):
        return _unverified("Codex sandbox configured but representative verification is not available")
    if not isinstance(context.get("executorVersion"), str) or not context.get("executorVersion"):
        return _unverified("active Codex executor version is not known; verification cannot be bound safely")
    if not isinstance(verification.get("executorVersion"), str) or not verification.get("executorVersion"):
        return _unverified("verification record does not identify the Codex executor version")
    if verification.get("provider") != "codex-native":
        return _unverified("verification provider does not match codex-native")
    if verification.get("platform") != context.get("platform"):
        recorded = verification.get("platform") if verification.get("platform") is not None else "NOT_CONFIGURED"
        return _unverified("verification platform " + str(recorded) + " does not match " + str(context.get("platform")))
    if verification.get("executorVersion") != context.get("executorVersion"):
        return _unverified("verification executor version does not match active Codex version")
    if verification.get("evidenceClass") not in _EVIDENCE_OK:
        return _unverified("verification evidence is not EXECUTED/MEASURED")

    filesystem = verification.get("filesystem") == "PASS"
    network = verification.get("network") == "PASS"
    requirement = context.get("requirement") or {}
    required_filesystem = requirement.get("filesystem") is not True or filesystem
    required_network = requirement.get("network") is not True or network
    if not (required_filesystem and required_network):
        return {
            "verified": False,
            "filesystem": filesystem,
            "network": network,
            "evidenceClass": verification.get("evidenceClass"),
            "reason": "representative Codex sandbox verification did not prove all required capabilities",
        }
    reason = verification.get("reason")
    return {
        "verified": True,
        "filesystem": filesystem,
        "network": network,
        "evidenceClass": verification.get("evidenceClass"),
        "reason": reason if reason is not None else "Codex sandbox capabilities verified for active platform/version",
    }


def is_codex_runtime(runtime: Any) -> bool:
    if not isinstance(runtime, dict) or not isinstance(runtime.get("command"), str):
        return False
    base = posixpath.basename(runtime["command"]).lower()
    return base in ("codex", "codex.exe", "codex.cmd")


def _strip_existing_isolation_flags(args: list) -> list:
    output: list = []
    index = 0
    while index < len(args):
        value = args[index]
        if value == "exec":
            index += 1
            continue
        if value in ("--sandbox", "-s", "--ask-for-approval"):
            index += 2
            continue
        if value in ("--dangerously-bypass-approvals-and-sandbox", "--full-auto"):
            index += 1
            continue
        if (
            value == "--config"
            and index + 1 < len(args)
            and isinstance(args[index + 1], str)
            and args[index + 1].startswith("sandbox_workspace_write.network_access=")
        ):
            index += 2
            continue
        output.append(value)
        index += 1
    return output


def _empty_capabilities() -> dict:
    return {"filesystem": False, "network": False, "credentials": False}


def _unverified(reason: str) -> dict:
    return {"verified": False, "filesystem": False, "network": False, "evidenceClass": "CODE_CONFIRMED", "reason": reason}
