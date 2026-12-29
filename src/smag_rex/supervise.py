"""Supervisor orchestration, ported from smag-governance/src/supervise.mjs (ADR-0028).

Control flow follows the source step by step. Declared divergences (ADR-0028):
- D-SUP-1 provenance: the source measures its own package and the host. This port measures the smag-rex repository and
  the Python host (``collect_provenance_probes``). Provenance values differ by design and are excluded from parity.
- D-SUP-2 durable approval in parity fixtures: a grant binds the baseline hash, which depends on fingerprints that differ
  by design (ADR-0002/0003). Durable approval is covered by the approval parity fixtures (ADR-0024), not here.
- D-SUP-1b harness hash manifest: smag-rex has no pyproject.toml, so the harness hash uses policy/project-state.json.
- D-SUP-3 executor and acceptance runners are injected. The default runner is ``run_process`` (ADR-0017 onward).
"""

from __future__ import annotations

import inspect
import os
import re
import platform
import shutil
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any, Optional

from .approval import create_approval_context, evaluate_durable_approval
from .base_drift import FilesystemFaultError, _error_code, capture_filesystem_baseline
from .codex_isolation import create_codex_isolation_provider
from .evidence_package import build_evidence_package
from .executor_harness import build_executor_harness
from .git_baseline import get_git_baseline
from .git_workspace import apply_promotion, backup_directory, is_git_repo, list_changed_files, restore_directory, run_git, summarize_changes
from .isolation import create_native_isolation_provider, prepare_isolation_execution
from .js_values import UNDEFINED, is_nullish, js_truthy, member, nullish, opt
from .mutation_adequacy import run_mutation_adequacy_gate
from .path_policy import evaluate_path_policy, validate_policy_shape
from .provenance import create_execution_provenance, environment_profile, hash_file_if_present, hash_harness_sources, probe_commit, probe_version_line
from .process_runner import run_process
from .simple_mutation_provider import SimpleMutationProvider

DEFAULT_FILESYSTEM_IGNORES = [".pytest_cache", "**/.pytest_cache"]
REPO_ROOT = Path(__file__).resolve().parents[2]


async def supervise(input_: Any, options: Optional[dict] = None) -> dict:
    options = {} if options is None else options
    started_ms = _now_ms()
    run = nullish(options.get("runProcess"), _default_run)
    isolation_provider = nullish(options.get("isolationProvider"), _resolve_isolation_provider(input_))

    target_workspace = _resolve_path(_member(input_, "targetWorkspace"))
    staging_root = _resolve_path(nullish(opt(input_, "stagingRoot"), tempfile.gettempdir()))
    staging_workspace = tempfile.mkdtemp(prefix="smag-staging-", dir=staging_root)

    result = _create_result(input_, target_workspace, staging_workspace)
    try:
        policy = nullish(opt(input_, "policy"), {})
        policy_check = validate_policy_shape(policy)
        if not policy_check["ok"]:
            result["finalDecision"] = "INTERNAL_FAILURE"
            result["reason"] = nullish(policy_check.get("reason"), "malformed policy")
            result["provenance"] = _provenance(input_)
            return _finish(result, started_ms)

        isolation_execution = await prepare_isolation_execution(
            opt(input_, "isolation"), isolation_provider, opt(input_, "runtime"),
            {"targetWorkspace": target_workspace, "stagingWorkspace": staging_workspace},
        )
        prepared_runtime = isolation_execution.pop("runtime", UNDEFINED)
        result["isolationResult"] = isolation_execution

        governed_runtime = nullish(prepared_runtime, opt(input_, "runtime"))
        governed_input = {**_as_dict(input_), "runtime": governed_runtime}
        result["provenance"] = _provenance(governed_input)

        if result["isolationResult"].get("status") == "BLOCKED_DEPENDENCY":
            result["finalDecision"] = "BLOCKED_DEPENDENCY"
            result["reason"] = nullish(result["isolationResult"].get("reason"), "required isolation unavailable")
            return _finish(result, started_ms)

        git_repo = await _is_git_repo_or_false(target_workspace)
        filesystem_policy = _merge_filesystem_policy(policy)
        faults = nullish(opt(opt(input_, "faultInjection"), "filesystem"), [])
        try:
            baseline = capture_filesystem_baseline(target_workspace, filesystem_policy, faults)
            result["filesystemObservation"] = (
                {"status": "PARTIAL",
                 "reason": "ignored non-essential filesystem paths were skipped during baseline capture",
                 "ignoredPaths": baseline.get("ignoredPaths", [])}
                if baseline["partialObservation"] else {"status": "PASS"}
            )
            result["baselineIdentity"] = _build_baseline_identity(target_workspace, git_repo, baseline)
        except Exception as error:  # noqa: BLE001 - the source turns any capture failure into a BLOCK observation
            message = str(error)
            result["filesystemObservation"] = _drop_undefined({
                "status": "BLOCK",
                "reason": message,
                "path": _error_path(error),
                "code": _error_code(error),
                "classification": _error_classification(error),
            })
            result["finalDecision"] = "BLOCKED"
            result["reason"] = message
            return _finish(result, started_ms)

        approval_context = create_approval_context({
            "workUnitId": opt(input_, "workUnitId"),
            "baselineIdentity": result["baselineIdentity"],
            "policy": None if is_nullish(opt(input_, "policy")) else opt(input_, "policy"),
        })
        approval = opt(input_, "approval")
        if _is_durable_approval(approval):
            result["nativeApproval"] = evaluate_durable_approval(
                {**_as_dict(approval), "kind": "execution"}, approval_context, {"now": options.get("approvalNow")})
        else:
            result["nativeApproval"] = _approval_status(approval)

        result["budgetResult"] = _policy_gate(opt(input_, "budget"))
        result["riskResult"] = _policy_gate(opt(input_, "risk"))
        if result["nativeApproval"].get("status") == "BLOCK":
            return _block(result, started_ms, "BLOCKED", result["nativeApproval"], "approval denied")
        if result["nativeApproval"].get("status") == "PENDING_APPROVAL":
            return _block(result, started_ms, "PENDING_APPROVAL", result["nativeApproval"], "approval required")
        if result["budgetResult"].get("status") == "BLOCK":
            return _block(result, started_ms, "BLOCKED", result["budgetResult"], "budget blocked")
        if result["riskResult"].get("status") == "BLOCK":
            return _block(result, started_ms, "BLOCKED", result["riskResult"], "risk blocked")

        if js_truthy(opt(input_, "dryRun")):
            result["targetMutated"] = False
            promotion_required = opt(opt(input_, "promotionApproval"), "required") is True
            if promotion_required:
                result["promotionApproval"] = {"status": "NOT_REQUIRED", "kind": "promotion",
                                               "reason": "dry run does not promote"}
            result["promotionResult"] = {"status": "SKIPPED_DRY_RUN"}
            result["finalDecision"] = "PASS"
            result["reason"] = "dry run completed successfully (no promotion)"
            return _finish(result, started_ms)

        await backup_directory(target_workspace, staging_workspace)

        if not git_repo:
            await run_git(staging_workspace, ["init"])
            await run_git(staging_workspace, ["config", "user.name", "smag"])
            await run_git(staging_workspace, ["config", "user.email", "smag@localhost"])
            await run_git(staging_workspace, ["add", "-A"])
            await run_git(staging_workspace, ["commit", "-m", "baseline", "--allow-empty"])

        harness_input = _harness_input(input_, staging_workspace, policy)
        result["executorHarness"] = build_executor_harness(harness_input)

        if callable(options.get("onExecutorStart")):  # the source only builds this payload when the hook exists
            await _call_optional(options["onExecutorStart"], {
                "command": member(governed_runtime, "command"),
                "args": nullish(member(governed_runtime, "args"), []),
                "cwd": staging_workspace,
            })

        adapter = options.get("executorAdapter")
        try:
            if js_truthy(adapter):
                runtime = await _call_method(adapter, "execute", {
                    "task": nullish(opt(input_, "task"), nullish(opt(input_, "taskDescription"), None)),
                    "command": member(governed_runtime, "command"),
                    "args": nullish(member(governed_runtime, "args"), []),
                    "cwd": staging_workspace,
                    "env": member(governed_runtime, "env"),
                    "envMode": member(governed_runtime, "envMode"),
                    "envAllow": member(governed_runtime, "envAllow"),
                    "sensitiveEnvKeys": member(governed_runtime, "sensitiveEnvKeys"),
                    "sensitiveValues": member(governed_runtime, "sensitiveValues"),
                    "timeoutMs": member(governed_runtime, "timeoutMs"),
                    "harness": result["executorHarness"],
                    "policy": policy,
                    "onEvent": options.get("onProcessEvent"),
                })
            else:
                runtime = await _call_run(run, {
                    "command": member(governed_runtime, "command"),
                    "args": nullish(member(governed_runtime, "args"), []),
                    "cwd": staging_workspace,
                    "env": member(governed_runtime, "env"),
                    "envMode": member(governed_runtime, "envMode"),
                    "envAllow": member(governed_runtime, "envAllow"),
                    "sensitiveEnvKeys": member(governed_runtime, "sensitiveEnvKeys"),
                    "sensitiveValues": member(governed_runtime, "sensitiveValues"),
                    "timeoutMs": member(governed_runtime, "timeoutMs"),
                    "onEvent": options.get("onProcessEvent"),
                })
        except Exception as error:  # noqa: BLE001 - the source records any executor exception as FAILED
            runtime = {"status": "FAILED", "kind": "executor-error", "error": str(error)}

        result["runtime"] = _runtime_projection(runtime)
        result["sessionId"] = _first_defined(
            opt(runtime, "sessionId"),
            _extract_session_id(opt(runtime, "stdout")),
            _extract_session_id(opt(runtime, "stderr")),
        )
        if not _runtime_succeeded(runtime):
            result["finalDecision"] = "RUNTIME_FAILED"
            result["reason"] = _first_truthy(*[opt(runtime, k) for k in ("error", "stderr", "stdout", "kind")])
            _rm(staging_workspace)
            return _finish(result, started_ms)

        staging_changes = await list_changed_files(staging_workspace)
        result["proposedChanges"] = summarize_changes(staging_changes)
        result["auditedChanges"] = [item for item in (_audit_change(change, policy) for change in result["proposedChanges"]) if item is not None]

        blocked = next((change for change in result["auditedChanges"] if change.get("ok") is False), None)
        if blocked is not None:
            result["auditResult"] = {"status": "BLOCK", "reason": blocked["reason"], "change": blocked["change"]}
            result["finalDecision"] = "BLOCKED"
            result["reason"] = blocked["reason"]
            _rm(staging_workspace)
            return _finish(result, started_ms)
        result["auditResult"] = {"status": "PASS"}

        hooks = opt(input_, "hooks")
        await _call_optional(opt(hooks, "beforeStagingAcceptance"), result)

        result["stagingAcceptance"] = await _evaluate_acceptance(opt(opt(input_, "acceptance"), "staging"), staging_workspace, run)
        if result["stagingAcceptance"].get("status") == "BLOCK":
            result["finalDecision"] = "FAILED_ACCEPTANCE"
            result["reason"] = nullish(result["stagingAcceptance"].get("reason"), "staging acceptance failed")
            _rm(staging_workspace)
            return _finish(result, started_ms)

        result["adequacyResult"] = await run_mutation_adequacy_gate(input_, staging_workspace, SimpleMutationProvider())
        if result["adequacyResult"].get("status") in ("EXECUTED_FAIL", "BLOCKED"):
            result["finalDecision"] = "FAILED_ACCEPTANCE"
            result["reason"] = nullish(result["adequacyResult"].get("reason"), "mutation adequacy failed")
            _rm(staging_workspace)
            return _finish(result, started_ms)

        promotion = opt(input_, "promotionApproval")
        if opt(promotion, "required") is True:
            promotion_context = create_approval_context({
                "workUnitId": opt(input_, "workUnitId"),
                "baselineIdentity": result["baselineIdentity"],
                "policy": None if is_nullish(opt(input_, "policy")) else opt(input_, "policy"),
                "auditedChanges": result["auditedChanges"],
            })
            result["promotionApproval"] = evaluate_durable_approval(
                {**_as_dict(promotion), "kind": "promotion"}, promotion_context, {"now": options.get("approvalNow")})
            if result["promotionApproval"].get("status") == "BLOCK":
                return _block(result, started_ms, "BLOCKED", result["promotionApproval"], "promotion approval denied or stale")
            if result["promotionApproval"].get("status") == "PENDING_APPROVAL":
                return _block(result, started_ms, "PENDING_APPROVAL", result["promotionApproval"], "promotion approval required")

        await _call_optional(opt(hooks, "beforePromotion"), result)

        if git_repo:
            current_baseline = get_git_baseline(target_workspace)
        else:
            current_baseline = capture_filesystem_baseline(target_workspace, filesystem_policy, faults)
        if (current_baseline.get("head") != result["baselineIdentity"].get("head")
                or current_baseline.get("fingerprint") != result["baselineIdentity"].get("fingerprint")):
            result["targetMutated"] = False
            result["finalDecision"] = "BLOCKED_BASE_DRIFT"
            result["reason"] = "target workspace drifted before promotion"
            _rm(staging_workspace)
            return _finish(result, started_ms)

        promotable = [item["change"] for item in result["auditedChanges"]]

        if not promotable:
            result["targetMutated"] = False
            result["promotionResult"] = {"status": "NOT_REQUIRED", "reason": "no promotable changes"}
            result["targetAcceptance"] = await _evaluate_acceptance(opt(opt(input_, "acceptance"), "target"), target_workspace, run)
            if result["targetAcceptance"].get("status") == "BLOCK":
                result["finalDecision"] = "FAILED_ACCEPTANCE"
                result["reason"] = nullish(result["targetAcceptance"].get("reason"), "target acceptance failed")
                return result
            result["finalDecision"] = "PASS"
            result["reason"] = "no promotable changes; target acceptance completed"
            return result

        backup_workspace = tempfile.mkdtemp(prefix="smag-backup-", dir=staging_root)
        try:
            await backup_directory(target_workspace, backup_workspace)
            try:
                apply_promotion(target_workspace, staging_workspace, promotable)
                result["targetMutated"] = True
                result["promotionResult"] = {"status": "PASS"}
                result["targetAcceptance"] = await _evaluate_acceptance(opt(opt(input_, "acceptance"), "target"), target_workspace, run)
                if result["targetAcceptance"].get("status") == "BLOCK":
                    restore_directory(backup_workspace, target_workspace)
                    result["rollbackResult"] = {"status": "PASS"}
                    result["targetMutated"] = False
                    result["finalDecision"] = "FAILED_ACCEPTANCE"
                    result["reason"] = nullish(result["targetAcceptance"].get("reason"), "target acceptance failed")
                    return result
                result["finalDecision"] = "PASS"
                result["reason"] = "promotion and acceptance completed"
                return result
            except Exception as error:  # noqa: BLE001 - the source rolls back and reports INTERNAL_FAILURE
                try:
                    restore_directory(backup_workspace, target_workspace)
                except Exception:  # noqa: BLE001 - the source ignores a failed restore here
                    pass
                result["rollbackResult"] = {"status": "PASS"}
                result["targetMutated"] = False
                result["finalDecision"] = "INTERNAL_FAILURE"
                result["reason"] = nullish(str(error), "promotion failed")
                return result
        finally:
            _rm(backup_workspace)
    except Exception as error:  # noqa: BLE001 - outer catch of the source
        result["finalDecision"] = "INTERNAL_FAILURE"
        result["reason"] = nullish(str(error), "unexpected failure")
        return result
    finally:
        _rm(staging_workspace)
        result["timings"]["totalMs"] = _now_ms() - started_ms
        try:
            result["evidencePackage"] = build_evidence_package(result, input_)
        except Exception as error:  # noqa: BLE001 - the source replaces the package with a minimal one
            result["finalDecision"] = "INTERNAL_FAILURE"
            result["reason"] = f"evidence package failure: {error}"
            result["evidencePackage"] = {
                "schemaVersion": 2,
                "workUnitId": result["workUnitId"],
                "finalDecision": "INTERNAL_FAILURE",
                "reason": result["reason"],
            }


# ---------------------------------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------------------------------

def _now_ms() -> int:
    return int(time.time() * 1000)


def _resolve_path(value: Any) -> str:
    if not isinstance(value, str):
        raise TypeError("The \"path\" argument must be of type string")
    return os.path.abspath(value)


def _member(obj: Any, key: str) -> Any:
    value = opt(obj, key)
    if is_nullish(value):
        raise TypeError(f"{key} is required")
    return value


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _drop_undefined(value: dict) -> dict:
    return {k: v for k, v in value.items() if v is not None and v is not UNDEFINED}


def _first_defined(*values: Any) -> Any:
    for value in values:
        if not is_nullish(value):
            return value
    return UNDEFINED


def _first_truthy(*values: Any) -> Any:
    """JavaScript ``a || b || c``: the first truthy value, else the last operand."""
    for value in values[:-1]:
        if js_truthy(value):
            return value
    return values[-1]


def _create_result(input_: Any, target: str, staging: str) -> dict:
    return {
        "schemaVersion": 1,
        "workUnitId": opt(input_, "workUnitId"),
        "sessionId": UNDEFINED,
        "targetWorkspace": target,
        "stagingWorkspace": staging,
        "baselineIdentity": UNDEFINED,
        "provenance": UNDEFINED,
        "evidencePackage": UNDEFINED,
        "isolationResult": {"status": "NOT_EVALUATED"},
        "runtime": UNDEFINED,
        "executorHarness": UNDEFINED,
        "proposedChanges": [],
        "auditedChanges": [],
        "auditResult": {"status": "NOT_EVALUATED"},
        "nativeApproval": {"status": "NOT_CONFIGURED"},
        "promotionApproval": {"status": "NOT_CONFIGURED", "kind": "promotion"},
        "budgetResult": {"status": "NOT_CONFIGURED"},
        "riskResult": {"status": "NOT_CONFIGURED"},
        "filesystemObservation": {"status": "NOT_EVALUATED"},
        "stagingAcceptance": {"status": "NOT_EVALUATED"},
        "adequacyResult": {"status": "NOT_EVALUATED"},
        "promotionResult": {"status": "NOT_EVALUATED"},
        "targetAcceptance": {"status": "NOT_EVALUATED"},
        "rollbackResult": {"status": "NOT_EVALUATED"},
        "targetMutated": False,
        "finalDecision": "INTERNAL_FAILURE",
        "reason": "",
        "timings": {"totalMs": 0},
    }


def _finish(result: dict, started_ms: int) -> dict:
    result["timings"]["totalMs"] = _now_ms() - started_ms
    return result


def _block(result: dict, started_ms: int, decision: str, status: dict, fallback: str) -> dict:
    result["finalDecision"] = decision
    result["reason"] = nullish(status.get("reason"), fallback)
    return _finish(result, started_ms)


def _rm(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


def _resolve_isolation_provider(input_: Any) -> Any:
    requested = opt(opt(input_, "isolation"), "provider")
    if requested == "codex-native":
        return create_codex_isolation_provider(platform=sys.platform, verification=opt(opt(input_, "isolation"), "verification"))
    return create_native_isolation_provider()


def _provenance(input_: Any) -> Any:
    return create_execution_provenance(input_, collect_provenance_probes())


def collect_provenance_probes() -> dict:
    """Probes for the Python host. The harness identity is the smag-rex repository (D-SUP-1)."""
    package_name = "smag-rex"
    package_version = UNDEFINED
    try:
        with open(REPO_ROOT / "pyproject.toml", "rb") as handle:
            project = tomllib.load(handle).get("project", {})
        package_name = project.get("name", package_name)
        package_version = project.get("version", UNDEFINED)
    except (OSError, tomllib.TOMLDecodeError):
        pass
    package = {"name": package_name}
    if package_version is not UNDEFINED:
        package["version"] = package_version
    return {
        "platform": sys.platform,
        "osRelease": platform.release(),
        "arch": platform.machine(),
        "runtimeVersion": "python " + platform.python_version(),
        "npmVersion": probe_version_line(["npm", "--version"]),
        "gitVersion": probe_version_line(["git", "--version"]),
        "profile": environment_profile(),
        "package": package,
        "agentInstructionsHash": hash_file_if_present(str(REPO_ROOT / "AGENTS.md")),
        "harnessSourceHash": hash_harness_sources(str(REPO_ROOT / "src" / "smag_rex"), str(REPO_ROOT / "policy" / "project-state.json")),
        "commit": probe_commit(str(REPO_ROOT)),
    }


async def _is_git_repo_or_false(root: str) -> bool:
    try:
        return bool(await is_git_repo(root))
    except Exception:  # noqa: BLE001 - the source's .catch(() => false)
        return False


def _merge_filesystem_policy(policy: Any) -> dict:
    extra = opt(policy, "ignore")
    base = dict(policy) if isinstance(policy, dict) else {}
    base["ignore"] = list(DEFAULT_FILESYSTEM_IGNORES) + (list(extra) if isinstance(extra, list) else [])
    return base


def _build_baseline_identity(target: str, git_repo: bool, filesystem_baseline: dict) -> dict:
    baseline = get_git_baseline(target) if git_repo else filesystem_baseline
    if not filesystem_baseline["partialObservation"]:
        return baseline
    return {
        **baseline,
        "partialObservation": True,
        "ignoredPaths": filesystem_baseline.get("ignoredPaths", []),
        "ignoredObservations": filesystem_baseline.get("ignoredObservations", []),
    }


def _error_path(error: BaseException) -> Any:
    if isinstance(error, FilesystemFaultError):
        return error.path
    filename = getattr(error, "filename", None)
    return filename if isinstance(filename, str) else None


def _error_classification(error: BaseException) -> Any:
    return error.classification if isinstance(error, FilesystemFaultError) else None


def _is_durable_approval(approval: Any) -> bool:
    return js_truthy(opt(approval, "grant")) or js_truthy(opt(approval, "kind")) or opt(approval, "mode") == "durable"


def _approval_status(approval: Any) -> dict:
    if not js_truthy(opt(approval, "required")):
        return {"status": "NOT_CONFIGURED"}
    granted = opt(approval, "granted")
    if granted is True:
        return {"status": "APPROVED", "kind": "legacy"}
    if granted is False:
        return {"status": "BLOCK", "kind": "legacy", "reason": nullish(opt(approval, "reason"), "approval denied/cancelled")}
    return {"status": "PENDING_APPROVAL", "kind": "legacy", "reason": nullish(opt(approval, "reason"), "approval required")}


def _policy_gate(gate: Any) -> dict:
    if not js_truthy(gate):
        return {"status": "NOT_CONFIGURED"}
    if opt(gate, "evaluated") is False:
        return {"status": "NOT_EVALUATED"}
    if opt(gate, "passed") is True:
        return {"status": "PASS"}
    if opt(gate, "passed") is False:
        return {"status": "BLOCK", "reason": nullish(opt(gate, "reason"), "policy blocked")}
    return {"status": "NOT_EVALUATED"}


def _harness_input(input_: Any, staging: str, policy: Any) -> dict:
    harness = opt(input_, "harness")

    def h(key: str) -> Any:
        return opt(harness, key)

    return {
        "workspaceRoot": staging,
        "task": nullish(opt(input_, "task"), nullish(opt(input_, "taskDescription"), "")),
        "policy": policy,
        "acceptance": nullish(opt(input_, "acceptance"), {}),
        "maxContextChars": h("maxContextChars"),
        "maxFiles": h("maxFiles"),
        "maxMutations": h("maxMutations"),
        "maxScannedFiles": h("maxScannedFiles"),
        "maxScannedBytes": h("maxScannedBytes"),
        "maxFileBytes": h("maxFileBytes"),
    }


async def _call_optional(hook: Any, payload: Any) -> None:
    if not callable(hook):
        return
    outcome = hook(payload)
    if inspect.isawaitable(outcome):
        await outcome


async def _call_method(target: Any, name: str, payload: dict) -> Any:
    method = target.get(name) if isinstance(target, dict) else getattr(target, name, None)
    outcome = method(payload)
    if inspect.isawaitable(outcome):
        outcome = await outcome
    return outcome


async def _call_run(run: Any, payload: dict) -> Any:
    outcome = run(payload)
    if inspect.isawaitable(outcome):
        outcome = await outcome
    return outcome


async def _default_run(payload: dict) -> dict:
    return await run_process(
        payload["command"],
        payload.get("args") or [],
        cwd=payload.get("cwd"),
        env_mode=nullish(payload.get("envMode"), "minimal"),
        env=payload.get("env"),
        env_allow=payload.get("envAllow"),
        timeout_ms=nullish(payload.get("timeoutMs"), 0),
        sensitive_env_keys=payload.get("sensitiveEnvKeys"),
        sensitive_values=payload.get("sensitiveValues"),
        signal=payload.get("signal"),
        on_event=payload.get("onEvent"),
    )


async def _evaluate_acceptance(acceptance: Any, cwd: str, run: Any) -> dict:
    if not js_truthy(acceptance):
        return {"status": "NOT_CONFIGURED"}
    outcome = await _call_run(run, {
        "command": opt(acceptance, "command"),
        "args": nullish(opt(acceptance, "args"), []),
        "cwd": cwd,
        "env": opt(acceptance, "env"),
        "envMode": opt(acceptance, "envMode"),
        "envAllow": opt(acceptance, "envAllow"),
        "sensitiveEnvKeys": opt(acceptance, "sensitiveEnvKeys"),
        "sensitiveValues": opt(acceptance, "sensitiveValues"),
        "timeoutMs": opt(acceptance, "timeoutMs"),
    })
    if not js_truthy(opt(outcome, "ok")) or opt(outcome, "code") != 0:
        reason = _first_truthy(opt(outcome, "stderr"), opt(outcome, "stdout"), opt(outcome, "kind"))
        return {"status": "BLOCK", "reason": reason, "code": opt(outcome, "code")}
    return {"status": "PASS", "code": opt(outcome, "code")}


def _runtime_succeeded(runtime: Any) -> bool:
    ok = opt(runtime, "ok")
    if isinstance(ok, bool):
        return ok
    return opt(runtime, "status") == "PASS"


def _runtime_projection(runtime: Any) -> dict:
    status = opt(runtime, "status")
    if is_nullish(status):
        if js_truthy(opt(runtime, "ok")):
            status = "PASS"
        elif opt(runtime, "kind") == "timeout":
            status = "TIMEOUT"
        elif opt(runtime, "kind") == "cancelled":
            status = "CANCELLED"
        else:
            status = "FAILED"
    error = opt(runtime, "error")
    error_text = UNDEFINED
    if js_truthy(error):
        error_text = str(error.get("message", error)) if isinstance(error, dict) else str(error)
    return {
        "status": status,
        "kind": opt(runtime, "kind"),
        "code": opt(runtime, "code"),
        "signal": opt(runtime, "signal"),
        "pid": opt(runtime, "pid"),
        "stdout": opt(runtime, "stdout"),
        "stderr": opt(runtime, "stderr"),
        "usage": nullish(opt(runtime, "usage"), None),
        "cost": nullish(opt(runtime, "cost"), None),
        "sessionId": nullish(opt(runtime, "sessionId"), None),
        "harnessTrajectory": nullish(opt(runtime, "harnessTrajectory"), None),
        "mcpDiagnostics": nullish(opt(runtime, "mcpDiagnostics"), None),
        "diagnostics": nullish(opt(runtime, "diagnostics"), None),
        "error": error_text,
    }


def _audit_change(change: dict, policy: Any) -> Optional[dict]:
    if change["kind"] == "renamed":
        paths = [change["oldPath"], change["newPath"]]
    else:
        paths = [change.get("path")]
    for candidate in paths:
        if _is_runtime_support_path(candidate):
            return None
        verdict = evaluate_path_policy(candidate, policy)
        if not verdict.allowed:
            return {"ok": False, "change": change, "reason": f"{candidate}: {verdict.reason}"}
    return {"ok": True, "change": change}


def _is_runtime_support_path(candidate: str) -> bool:
    return candidate.startswith(".home/") or candidate == ".home" or candidate.startswith(".xdg/") or candidate == ".xdg"


_SESSION_PATTERNS = [
    re.compile(r'"sessionID"\s*:\s*"([^"]+)"'),
    re.compile(r"sessionID=([A-Za-z0-9._:-]+)"),
    re.compile(r"session id[:=]\s*([A-Za-z0-9._:-]+)", re.IGNORECASE),
]


def _extract_session_id(text: Any) -> Any:
    if not isinstance(text, str) or text == "":
        return UNDEFINED
    for pattern in _SESSION_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(1)
    return UNDEFINED
