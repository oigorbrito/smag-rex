"""Evidence package, ported from smag-governance/src/evidence-package.mjs (ADR-0027).

Each stage records requested / executed / result / evidenceClass. The invariant "PASS requires executed" is
enforced by ``_record``. Stage values follow JavaScript defaults: a missing value (UNDEFINED) takes the default, but
an explicit null is used as-is and throws when its ``status`` is read, as in the source.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .js_values import UNDEFINED, is_finite_number, is_nullish, js_string, js_truthy, js_utf8, member, nullish, opt
from .reproduction_manifest import generate_reproduction_manifest

EVIDENCE_PACKAGE_SCHEMA_VERSION = 2


class EvidenceInvariantError(Exception):
    pass


def build_evidence_package(result: Any, input_: Any = UNDEFINED) -> dict:
    if input_ is UNDEFINED:
        input_ = {}
    # The source reads result.workUnitId and input.task first, so a null result or input throws.
    work_unit_id = member(result, "workUnitId")
    manifest = generate_reproduction_manifest(result, input_)
    approval = opt(input_, "approval")
    acceptance = opt(input_, "acceptance")
    adequacy = opt(input_, "acceptanceAdequacy")
    adequacy_mode = opt(adequacy, "mode")
    promotion_approval = opt(input_, "promotionApproval")
    dry_run = member(input_, "dryRun")

    stages = {
        "isolation": _isolation_stage(result, input_),
        "filesystem": _filesystem_stage(result),
        "executionApproval": _simple_gate(opt(approval, "required") is True, opt(result, "nativeApproval")),
        "budget": _simple_gate(not is_nullish(opt(input_, "budget")), opt(result, "budgetResult")),
        "risk": _simple_gate(not is_nullish(opt(input_, "risk")), opt(result, "riskResult")),
        "runtime": _runtime_stage(result),
        "audit": _evaluated_stage(True, opt(result, "auditResult")),
        "stagingAcceptance": _acceptance_stage(not is_nullish(opt(acceptance, "staging")), opt(result, "stagingAcceptance")),
        "mutationAdequacy": _adequacy_stage(
            (not is_nullish(adequacy_mode)) and adequacy_mode != "off", opt(result, "adequacyResult")),
        "promotionApproval": _simple_gate(
            opt(promotion_approval, "required") is True and not js_truthy(dry_run),
            opt(result, "promotionApproval")),
        "promotion": _promotion_stage(result, dry_run),
        "targetAcceptance": _acceptance_stage(
            (not is_nullish(opt(acceptance, "target"))) and not js_truthy(dry_run), opt(result, "targetAcceptance")),
        "rollback": _rollback_stage(result),
    }

    total = opt(opt(result, "timings"), "totalMs")
    return {
        "schemaVersion": EVIDENCE_PACKAGE_SCHEMA_VERSION,
        "workUnitId": work_unit_id,
        "finalDecision": opt(result, "finalDecision"),
        "reason": _or_undefined(opt(result, "reason")),
        "provenance": opt(result, "provenance"),
        "reproductionManifest": manifest,
        "runtimeFacts": _runtime_facts(result),
        "harnessFacts": _harness_facts(result),
        "stages": stages,
        "totalDurationMs": total if is_finite_number(total) else None,
    }


def _or_undefined(value: Any) -> Any:
    """JavaScript ``value || undefined``."""
    return value if js_truthy(value) else UNDEFINED


def _isolation_stage(result: Any, input_: Any) -> dict:
    requested = not is_nullish(opt(input_, "isolation"))
    value = nullish(opt(result, "isolationResult"), {"status": "NOT_EVALUATED"})
    status = opt(value, "status")
    executed = requested and status not in ("NOT_EVALUATED", "NOT_CONFIGURED")
    evidence_class = _classify(requested, executed)
    attested = opt(opt(value, "attestation"), "evidenceClass")
    if executed and js_truthy(attested):
        evidence_class = attested
    if executed and status == "BLOCKED_DEPENDENCY" and evidence_class == "EXECUTED":
        evidence_class = "CODE_CONFIRMED"
    return _record(requested, executed, _normalized(requested, executed, status), evidence_class, opt(value, "reason"))


def _filesystem_stage(result: Any) -> dict:
    value = nullish(opt(result, "filesystemObservation"), {"status": "NOT_EVALUATED"})
    status = opt(value, "status")
    requested = status != "NOT_EVALUATED"
    executed = requested
    return _record(requested, executed, _normalized(requested, executed, status), _classify(requested, executed),
                   opt(value, "reason"))


def _value_or_default(value: Any) -> Any:
    """A parameter default applies only to undefined; null stays null and throws on property reads."""
    return {} if value is UNDEFINED else value


def _simple_gate(requested: bool, value: Any = UNDEFINED) -> dict:
    value = _value_or_default(value)
    status = nullish(member(value, "status"), "NOT_EVALUATED")
    executed = requested and status not in ("NOT_EVALUATED", "NOT_CONFIGURED")
    return _record(requested, executed, _normalized(requested, executed, status), _classify(requested, executed),
                   opt(value, "reason"))


def _runtime_stage(result: Any) -> dict:
    requested = True
    runtime = opt(result, "runtime")
    executed = not is_nullish(runtime)
    status = member(runtime, "status") if executed else "NOT_EXECUTED"
    return _record(requested, executed, status, _classify(requested, executed), opt(runtime, "error"))


def _evaluated_stage(requested: bool, value: Any = UNDEFINED) -> dict:
    value = _value_or_default(value)
    status = nullish(member(value, "status"), "NOT_EVALUATED")
    executed = requested and status != "NOT_EVALUATED"
    return _record(requested, executed, _normalized(requested, executed, status), _classify(requested, executed),
                   opt(value, "reason"))


def _acceptance_stage(requested: bool, value: Any = UNDEFINED) -> dict:
    value = _value_or_default(value)
    status = nullish(member(value, "status"), "NOT_EVALUATED")
    executed = requested and status in ("PASS", "BLOCK")
    return _record(requested, executed, _normalized(requested, executed, status), _classify(requested, executed),
                   opt(value, "reason"))


def _promotion_stage(result: Any, dry_run: Any) -> dict:
    requested = not js_truthy(dry_run)
    promotion = opt(result, "promotionResult")
    status = nullish(opt(promotion, "status"), "NOT_EVALUATED")
    executed = requested and status == "PASS"
    final = "NOT_REQUESTED" if js_truthy(dry_run) else _normalized(requested, executed, status)
    return _record(requested, executed, final, _classify(requested, executed), opt(promotion, "reason"))


def _adequacy_stage(requested: bool, value: Any = UNDEFINED) -> dict:
    value = _value_or_default(value)
    status = nullish(member(value, "status"), "NOT_EVALUATED")
    executed = requested and status not in ("NOT_EVALUATED", "NOT_CONFIGURED", "NOT_REQUIRED")
    return _record(requested, executed, _normalized(requested, executed, status), _classify(requested, executed),
                   opt(value, "reason"))


def _rollback_stage(result: Any) -> dict:
    rollback = opt(result, "rollbackResult")
    status = nullish(opt(rollback, "status"), "NOT_EVALUATED")
    requested = status != "NOT_EVALUATED"
    executed = status == "PASS"
    return _record(requested, executed, _normalized(requested, executed, status), _classify(requested, executed),
                   opt(rollback, "reason"))


def _normalized(requested: bool, executed: bool, status: Any) -> Any:
    if not requested:
        return "NOT_CONFIGURED"
    if not executed and status in ("NOT_EVALUATED", "NOT_CONFIGURED"):
        return "NOT_EXECUTED"
    return status


def _classify(requested: bool, executed: bool) -> str:
    if not requested:
        return "NOT_CONFIGURED"
    if not executed:
        return "NOT_EXECUTED"
    return "EXECUTED"


def _record(requested: bool, executed: bool, result: Any, evidence_class: Any, reason: Any) -> dict:
    # Unreachable by construction for every stage above (kept for fidelity with the source invariant).
    if result == "PASS" and not executed:
        raise EvidenceInvariantError("evidence invariant violated: PASS requires executed=true")
    return {
        "requested": requested,
        "executed": executed,
        "result": result,
        "evidenceClass": evidence_class,
        "reason": _or_undefined(reason),
        "durationMs": None,
    }


def _runtime_facts(result: Any) -> dict | None:
    runtime = opt(result, "runtime")
    if not js_truthy(runtime):
        return {"sessionId": None, "usage": None, "cost": None, "harnessTrajectory": None,
                "mcpDiagnostics": None, "diagnostics": None}
    return {
        "sessionId": _null(nullish(opt(result, "sessionId"), opt(runtime, "sessionId"))),
        "usage": _null(opt(runtime, "usage")),
        "cost": _null(opt(runtime, "cost")),
        "harnessTrajectory": _null(opt(runtime, "harnessTrajectory")),
        "mcpDiagnostics": _null(opt(runtime, "mcpDiagnostics")),
        "diagnostics": _null(opt(runtime, "diagnostics")),
    }


def _null(value: Any) -> Any:
    """JavaScript ``value ?? null``."""
    return None if is_nullish(value) else value


def _harness_facts(result: Any) -> dict | None:
    harness = opt(result, "executorHarness")
    if not js_truthy(harness):
        return None
    repository = opt(harness, "repository")
    rendered = js_string(nullish(opt(repository, "rendered"), ""))
    phases = opt(harness, "phases")
    phase_ids = []
    if isinstance(phases, list):
        phase_ids = [pid for pid in (opt(phase, "id") for phase in phases) if js_truthy(pid)]
    selected = opt(repository, "selectedFiles")
    return {
        "schemaVersion": _null(opt(harness, "schemaVersion")),
        "variant": _null(opt(harness, "variant")),
        "strategy": _null(opt(harness, "strategy")),
        "phaseIds": phase_ids,
        "limits": _null(opt(harness, "limits")),
        "repository": {
            "mapKind": _null(opt(repository, "mapKind")),
            "selectedFileCount": len(selected) if isinstance(selected, list) else 0,
            "totalCandidateFiles": _null(opt(repository, "totalCandidateFiles")),
            "policyOmittedFiles": _null(opt(repository, "policyOmittedFiles")),
            "scannedFiles": _null(opt(repository, "scannedFiles")),
            "scannedBytes": _null(opt(repository, "scannedBytes")),
            "skippedLargeFiles": _null(opt(repository, "skippedLargeFiles")),
            "scanTruncated": _null(opt(repository, "scanTruncated")),
            "mapSha256": hashlib.sha256(js_utf8(rendered)).hexdigest(),
        },
    }
