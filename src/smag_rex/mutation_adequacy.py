"""Mutation adequacy gate, ported from smag-governance/src/mutation-adequacy.mjs (ADR-0025).

Declared divergences from the source (ADR-0025). The source outcome for each is kept in the fixture as evidence:

* D-MUT-2 (fail-open in the source): an execution error (acceptance command missing, no acceptance target configured,
  mutation application failure) is counted as a killed mutant, so the gate could return EXECUTED_PASS without running
  any usable acceptance check. The port returns BLOCKED. AGENTS.md: unexecuted evidence is never PASS.
* D-MUT-3: directory entries are visited in code-point order. The source uses ``localeCompare`` and ``readdir``
  order. Hash values are compared only within one run, so the order only needs to be deterministic.
* D-MUT-5: a scratch copy that fails (for example a dangling symlink) returns BLOCKED. The source lets the error escape.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import time
from typing import Any, Optional

from .mini_swe_command_broker import js_truthy

_SKIP_NAMES = frozenset({".git", "node_modules"})


class MutationAdequacyProvider:
    async def prepare_mutation(self, input_value: Any, target_workspace: str) -> list:
        raise NotImplementedError("Not implemented")

    async def apply_mutation_in_scratch(self, mutation: dict, scratch_workspace: str) -> None:
        raise NotImplementedError("Not implemented")

    async def run_relevant_acceptance(self, mutation: dict, scratch_workspace: str, input_value: Any) -> bool:
        """True if the acceptance check passed on the mutant (the mutant survived)."""
        raise NotImplementedError("Not implemented")


class MutationExecutionError(RuntimeError):
    """Raised by providers for infrastructure failures; the gate reports BLOCKED, never a kill."""


def hash_directory(directory: str) -> str:
    digest = hashlib.sha256()

    def scan(current: str) -> None:
        with os.scandir(current) as iterator:
            entries = sorted(iterator, key=lambda entry: entry.name)
        for entry in entries:
            if entry.name in _SKIP_NAMES:
                continue
            full = os.path.join(current, entry.name)
            if entry.is_symlink():
                digest.update(f"L {full}".encode("utf-8"))
                digest.update(os.readlink(full).encode("utf-8"))
            elif entry.is_dir(follow_symlinks=False):
                scan(full)
            else:
                digest.update(f"F {full}".encode("utf-8"))
                with open(full, "rb") as handle:
                    digest.update(handle.read())

    scan(directory)
    return digest.hexdigest()


def _blocked(reason: str) -> dict:
    return {"status": "BLOCKED", "reason": reason, "evidence": []}


async def run_mutation_adequacy_gate(input_value: Any, target_workspace: str, provider: Optional[MutationAdequacyProvider]) -> dict:
    config = (input_value or {}).get("acceptanceAdequacy") if isinstance(input_value, dict) else None
    if not isinstance(config, dict) or config.get("mode") == "off":
        return {"status": "NOT_CONFIGURED", "evidence": []}

    if provider is None:
        if config.get("mode") == "required":
            return {"status": "BLOCKED", "reason": "provider unavailable when REQUIRED", "evidence": []}
        return {"status": "NOT_EXECUTED", "reason": "provider unavailable when OPTIONAL", "evidence": []}

    baseline_hash = hash_directory(target_workspace)

    try:
        mutations = await provider.prepare_mutation(input_value, target_workspace)
    except Exception as error:  # noqa: BLE001 - reported as BLOCKED, as the source does
        return _blocked(f"prepareMutation failed: {error}")

    if not mutations:
        return _blocked("zero mutations cannot produce PASS")

    max_mutations = config.get("maxMutations")
    max_mutations = int(max_mutations) if js_truthy(max_mutations) else 10
    to_execute = mutations[:max_mutations]

    all_killed = True
    evidence: list = []
    for mutation in to_execute:
        scratch = tempfile.mkdtemp(prefix="smag-mut-")
        try:
            try:
                _copy_scratch(target_workspace, scratch)
            except (OSError, shutil.Error) as error:
                return _blocked(f"scratch copy failed (fail-closed): {error}")

            started = time.monotonic()
            try:
                await provider.apply_mutation_in_scratch(mutation, scratch)
            except Exception as error:  # noqa: BLE001
                return _blocked(f"mutation application failed (fail-closed): {error}")
            try:
                passed = await provider.run_relevant_acceptance(mutation, scratch, input_value)
            except Exception as error:  # noqa: BLE001
                return _blocked(f"acceptance execution failed (fail-closed): {error}")
            killed = not passed
            duration_ms = int((time.monotonic() - started) * 1000)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

        if hash_directory(target_workspace) != baseline_hash:
            return _blocked("target contamination fails closed")

        evidence.append({
            "mutationId": mutation.get("id"),
            "mutationClass": mutation.get("mutationClass"),
            "targetArtifact": mutation.get("targetArtifact"),
            "behaviorClaim": mutation.get("behaviorClaim"),
            "acceptanceCheck": mutation.get("acceptanceCheck"),
            "killed": killed,
            "durationMs": duration_ms,
        })
        if not killed:
            all_killed = False

    return {"status": "EXECUTED_PASS" if all_killed else "EXECUTED_FAIL", "evidence": evidence}


def _copy_scratch(source: str, destination: str) -> None:
    """Dereferencing copy without .git and node_modules at any depth; node_modules is then linked, as in the source."""
    shutil.copytree(
        source,
        destination,
        symlinks=False,
        ignore=lambda _directory, names: [name for name in names if name in _SKIP_NAMES],
        dirs_exist_ok=True,
    )
    target_modules = os.path.join(source, "node_modules")
    if os.path.lexists(target_modules):
        os.symlink(target_modules, os.path.join(destination, "node_modules"))
