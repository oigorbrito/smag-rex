"""Reproduction manifest, ported from smag-governance/src/reproduction-manifest.mjs (ADR-0027).

The manifest hash is the structured hash of the manifest object. Keys the source leaves undefined are kept as
UNDEFINED values, because the source hashes them as the text "undefined" (they are not dropped).
"""

from __future__ import annotations

from typing import Any

from .js_values import UNDEFINED, is_nullish, js_truthy, member, nullish, opt
from .provenance import hash_structured

_NOT_CONFIGURED = "NOT_CONFIGURED"


def generate_reproduction_manifest(result: Any, input_: Any) -> dict:
    # The source reads these fields without optional chaining, so a null result or input throws. Both are reproduced
    # by member(); fields read with ?. stay on opt().
    task = member(input_, "task")
    if is_nullish(task):
        task = nullish(member(input_, "summary"), _NOT_CONFIGURED)

    harness = opt(result, "executorHarness")
    rendered = opt(opt(harness, "repository"), "rendered")
    provenance = opt(result, "provenance")

    if js_truthy(rendered):
        phases = opt(harness, "phases")
        if is_nullish(phases):
            phase_ids: Any = UNDEFINED
        elif isinstance(phases, list):
            phase_ids = [member(phase, "id") for phase in phases]
        else:
            raise TypeError("harness.phases.map is not a function")  # source: non-array phases throw
        harness_identity = hash_structured({
            "strategy": opt(harness, "strategy"),
            "phases": phase_ids,
            "limits": opt(harness, "limits"),
            "repositoryMap": rendered,
        })
    else:
        harness_identity = _NOT_CONFIGURED

    manifest = {
        "version": 1,
        "claimId": member(result, "workUnitId"),
        "sourceCommit": nullish(opt(opt(provenance, "harness"), "commit"), _NOT_CONFIGURED),
        "inputIdentity": hash_structured(task),
        "targetWorkspaceIdentity": nullish(member(result, "baselineIdentity"), _NOT_CONFIGURED),
        "executorIdentity": nullish(opt(opt(provenance, "executor"), "name"), _NOT_CONFIGURED),
        "executorVersion": nullish(opt(opt(provenance, "executor"), "version"), _NOT_CONFIGURED),
        "runtimeIdentity": nullish(opt(opt(provenance, "environment"), "fingerprintSha256"), _NOT_CONFIGURED),
        "dependencyIdentity": _NOT_CONFIGURED,
        "policyHash": nullish(opt(opt(provenance, "configuration"), "policyHashSha256"), _NOT_CONFIGURED),
        "configHash": nullish(opt(opt(provenance, "configuration"), "runtimePolicyHashSha256"), _NOT_CONFIGURED),
        "harnessIdentity": harness_identity,
        "procedureIdentity": nullish(opt(opt(provenance, "configuration"), "acceptanceHashSha256"), _NOT_CONFIGURED),
        "expectedResult": "PASS",
        "observedResult": member(result, "finalDecision"),
        "rawEvidenceRef": nullish(member(result, "evidenceRef"), _NOT_CONFIGURED),
        "duration": nullish(opt(member(result, "timings"), "totalMs"), 0),
    }
    return {"manifest": manifest, "manifestHash": hash_structured(manifest)}
