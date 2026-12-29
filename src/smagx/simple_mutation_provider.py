"""Minimal text-level mutation provider, ported from smag-governance/src/simple-mutation-provider.mjs (ADR-0025).

It is a heuristic, not an AST mutator: it matches ``===``, ``!==``, ``true`` and ``false`` anywhere in ``.js``/``.mjs``
files, including comments and identifiers such as ``trueValue``. Equivalent mutants therefore count as survivors. This
limitation is kept on purpose and recorded; it is not a claim of mutation adequacy.

Divergences (ADR-0025):
* D-MUT-1: the source documents a limit of two mutations but enforces it per directory, so sibling directories produce
  more. The port stops at two in total.
* D-MUT-4: ids are ``mut-<index>`` instead of ``mut-<Date.now()>-<index>``.
* Positions are code-point offsets. They equal the source's UTF-16 offsets only for BMP-only text.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .mutation_adequacy import MutationAdequacyProvider, MutationExecutionError

MAX_MUTATIONS = 2
_PATTERN = re.compile(r"===|!==|true|false")
_SKIP_NAMES = frozenset({".git", "node_modules"})
_REPLACEMENTS = {
    "===": ("!==", "Equality negated"),
    "!==": ("===", "Inequality negated"),
    "true": ("false", "Boolean negated"),
    "false": ("true", "Boolean negated"),
}


class SimpleMutationProvider(MutationAdequacyProvider):
    async def prepare_mutation(self, input_value: Any, target_workspace: str) -> list:
        mutations: list = []

        def scan(current: str) -> None:
            if len(mutations) >= MAX_MUTATIONS:
                return
            with os.scandir(current) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name)
            for entry in entries:
                if len(mutations) >= MAX_MUTATIONS:
                    return
                if entry.name in _SKIP_NAMES:
                    continue
                full = os.path.join(current, entry.name)
                if entry.is_dir(follow_symlinks=False):
                    scan(full)
                elif entry.name.endswith((".mjs", ".js")):
                    content = Path(full).read_bytes().decode("utf-8", errors="replace")
                    for match in _PATTERN.finditer(content):
                        original = match.group(0)
                        replacement, claim = _REPLACEMENTS[original]
                        mutations.append({
                            "id": f"mut-{len(mutations)}",
                            "mutationClass": "OperatorReplacement",
                            "targetArtifact": os.path.relpath(full, target_workspace),
                            "behaviorClaim": claim,
                            "acceptanceCheck": "generic",
                            "_position": match.start(),
                            "_original": original,
                            "_replacement": replacement,
                        })
                        if len(mutations) >= MAX_MUTATIONS:
                            return

        scan(target_workspace)
        return mutations

    async def apply_mutation_in_scratch(self, mutation: dict, scratch_workspace: str) -> None:
        full = os.path.join(scratch_workspace, mutation["targetArtifact"])
        content = Path(full).read_bytes().decode("utf-8", errors="replace")
        position = mutation["_position"]
        new_content = content[:position] + mutation["_replacement"] + content[position + len(mutation["_original"]):]
        Path(full).write_bytes(new_content.encode("utf-8"))

    async def run_relevant_acceptance(self, mutation: dict, scratch_workspace: str, input_value: Any) -> bool:
        acceptance = (input_value or {}).get("acceptance") if isinstance(input_value, dict) else None
        target = acceptance.get("target") if isinstance(acceptance, dict) else None
        if not isinstance(target, dict) or not target.get("command"):
            raise MutationExecutionError("Missing acceptance target command")
        args = target.get("args") or []
        timeout_ms = target.get("timeoutMs") or 5000
        try:
            result = subprocess.run(
                [target["command"], *args],
                cwd=scratch_workspace,
                capture_output=True,
                timeout=timeout_ms / 1000,
            )
        except subprocess.TimeoutExpired:
            return False  # the source's execFile fails on timeout, which counts as a kill
        except OSError as error:
            raise MutationExecutionError(f"acceptance command could not run: {error}") from error
        return result.returncode == 0
