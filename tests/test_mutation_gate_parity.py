"""Parity replay of smag-governance/src/mutation-adequacy.mjs and simple-mutation-provider.mjs (ADR-0025).

Fixture: tests/fixtures/mutation_gate_parity.json (13 scenarios, recorded by tests/fixtures/mutation_generators/gen-mut.mjs).
Each scenario is rebuilt in a temporary workspace and run through the port. Declared divergences are listed in DIVERGENCE;
the source outcome stays in the fixture as evidence.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.mutation_adequacy import run_mutation_adequacy_gate  # noqa: E402
from smag_rex.simple_mutation_provider import SimpleMutationProvider  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "mutation_gate_parity.json"

# scenario -> (source status or "THREW", port status)
DIVERGENCE = {
    "missing-command-source-fail-open": ("EXECUTED_PASS", "BLOCKED"),
    "no-target-source-fail-open": ("EXECUTED_PASS", "BLOCKED"),
    "broken-symlink-source-throws": ("THREW", "BLOCKED"),
}
# D-MUT-1: the port keeps at most two mutations in total, so it compares against the first two source mutations.
SOURCE_LIMIT = 2
PREPARE_KEYS = ("mutationClass", "targetArtifact", "behaviorClaim", "acceptanceCheck", "_original", "_replacement", "_position")
EVIDENCE_KEYS = ("mutationClass", "targetArtifact", "behaviorClaim", "acceptanceCheck", "killed")


def _build(workspace: str, files: dict) -> None:
    for rel, body in files.items():
        full = os.path.join(workspace, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        if isinstance(body, dict) and "symlink" in body:
            os.symlink(body["symlink"], full)
        else:
            Path(full).write_text(body, encoding="utf-8")


def _run(scenario: dict, prepared_only: bool = False):
    tmp = tempfile.mkdtemp(prefix="mut-parity-")
    try:
        workspace = os.path.join(tmp, "ws")
        os.makedirs(workspace)
        _build(workspace, scenario.get("files", {}))
        provider = None if scenario.get("provider") == "none" else SimpleMutationProvider()
        if prepared_only:
            return asyncio.run(SimpleMutationProvider().prepare_mutation(scenario["input"], workspace))
        return asyncio.run(run_mutation_adequacy_gate(scenario["input"], workspace, provider))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class MutationGateParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = json.loads(FIX.read_text())["rows"]

    def test_every_scenario_matches_the_source_or_its_declared_divergence(self):
        for row in self.rows:
            scenario = row["scenario"]
            with self.subTest(scenario=row["id"]):
                source = row["outcome"]
                if row["prepared"] is not None:  # provider-less scenarios record no prepare step
                    prepared = _run(scenario, prepared_only=True)
                    expected_prepared = row["prepared"] or []
                    self.assertEqual(
                        [{k: p[k] for k in PREPARE_KEYS} for p in prepared],
                        [{k: e[k] for k in PREPARE_KEYS} for e in expected_prepared[:SOURCE_LIMIT]],
                    )
                actual = _run(scenario)
                if row["id"] in DIVERGENCE:
                    source_status, port_status = DIVERGENCE[row["id"]]
                    if source_status == "THREW":
                        self.assertIn("threw", source)
                    else:
                        self.assertEqual(source["status"], source_status)
                    self.assertEqual(actual["status"], port_status, row["id"])
                    self.assertTrue(actual.get("reason"), "a BLOCKED result must carry a reason")
                    continue
                self.assertNotIn("threw", source)
                self.assertEqual(actual["status"], source["status"])
                if "reason" in source and source["reason"] is not None:
                    self.assertEqual(actual.get("reason"), source["reason"])
                self.assertEqual(
                    [{k: e[k] for k in EVIDENCE_KEYS} for e in actual["evidence"]],
                    [{k: e[k] for k in EVIDENCE_KEYS} for e in source["evidence"][:SOURCE_LIMIT]],
                )

    def test_mutation_limit_is_two_across_the_whole_workspace(self):
        scenario = next(r["scenario"] for r in self.rows if r["id"] == "cap-across-directories")
        self.assertEqual(len(_run(scenario, prepared_only=True)), 2)

    def test_hash_directory_ignores_git_and_node_modules_and_detects_change(self):
        from smag_rex.mutation_adequacy import hash_directory

        tmp = tempfile.mkdtemp(prefix="hash-")
        try:
            os.makedirs(os.path.join(tmp, ".git"))
            os.makedirs(os.path.join(tmp, "node_modules"))
            Path(tmp, "a.txt").write_text("x")
            before = hash_directory(tmp)
            Path(tmp, ".git", "HEAD").write_text("changed")
            Path(tmp, "node_modules", "p.js").write_text("changed")
            self.assertEqual(hash_directory(tmp), before)
            Path(tmp, "a.txt").write_text("y")
            self.assertNotEqual(hash_directory(tmp), before)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_contamination_is_blocked(self):
        from smag_rex.mutation_adequacy import MutationAdequacyProvider

        class Contaminating(MutationAdequacyProvider):
            def __init__(self, workspace):
                self.workspace = workspace

            async def prepare_mutation(self, input_value, target):
                return [{"id": "m", "mutationClass": "X", "targetArtifact": "a.txt", "behaviorClaim": "c", "acceptanceCheck": "g"}]

            async def apply_mutation_in_scratch(self, mutation, scratch):
                # Writes into the real target instead of the scratch copy: the gate must catch it.
                Path(self.workspace, "a.txt").write_text("touched")

            async def run_relevant_acceptance(self, mutation, scratch, input_value):
                return False

        tmp = tempfile.mkdtemp(prefix="contam-")
        try:
            ws = os.path.join(tmp, "ws")
            os.makedirs(ws)
            Path(ws, "a.txt").write_text("orig")
            result = asyncio.run(run_mutation_adequacy_gate(
                {"acceptanceAdequacy": {"mode": "required"}}, ws, Contaminating(ws)))
            self.assertEqual(result["status"], "BLOCKED")
            self.assertEqual(result["reason"], "target contamination fails closed")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
