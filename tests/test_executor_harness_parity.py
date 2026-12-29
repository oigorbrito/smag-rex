"""Parity replay of executor-harness.mjs (ADR-0027).

Fixture: tests/fixtures/executor_harness_parity.json, recorded by tests/fixtures/harness_generators/gen-harness.mjs:
- 47 harness scenarios. Each materialises a file tree, runs buildExecutorHarness and records the output or error.
- trajectory-guard sequences, with each step's return value or the source's exact error message.
- collation evidence: the printable-ASCII order of localeCompare and 3000 sampled pairs.

Declared divergences (ADR-0027):
- D-HAR-1: a non-ASCII entry name is ordered by ICU in the source; the port raises UnsupportedCollationError.
- D-HAR-2: the builder is synchronous.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from smag_rex import executor_harness as H  # noqa: E402
from smag_rex.js_values import UNDEFINED  # noqa: E402
from test_provenance_parity import dec  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "executor_harness_parity.json"


def strip(value):
    if isinstance(value, dict):
        return {k: strip(v) for k, v in value.items() if v is not UNDEFINED}
    if isinstance(value, list):
        return [strip(v) for v in value]
    return value


def materialize(directory: str, tree: list) -> None:
    for entry in tree:
        full = os.path.join(directory, entry["path"])
        os.makedirs(os.path.dirname(full), exist_ok=True)
        if "symlink" in entry:
            os.symlink(entry["symlink"], full)
        elif "hex" in entry:
            Path(full).write_bytes(bytes.fromhex(entry["hex"]))
        elif "fill" in entry:
            Path(full).write_text(entry["fill"]["char"] * entry["fill"]["count"])
        else:
            Path(full).write_text(entry.get("content", ""), encoding="utf-8")


DIVERGENT_IDS = {"non-ascii-filename-is-declared-divergence"}


class ExecutorHarnessParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(FIX.read_text())
        cls.rows = cls.data["rows"]
        cls.tmp = tempfile.mkdtemp(prefix="smag-rex-harness-")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run(self, row):
        case = row["input"]
        directory = os.path.join(self.tmp, row["id"])
        os.makedirs(directory, exist_ok=True)
        materialize(directory, case.get("tree", []))
        raw = case["input"]
        if raw is None:
            return H.build_executor_harness(None)
        input_ = dict(dec(raw))
        if "policy" not in raw and not row["id"].startswith("no-policy"):
            input_["policy"] = {"allow": ["**"]}
        if "workspaceRoot" not in raw:
            input_["workspaceRoot"] = directory
        return H.build_executor_harness(input_)

    def test_harness_outputs_match_source_for_every_scenario(self):
        for row in self.rows:
            if row["kind"] != "harness":
                continue
            with self.subTest(row=row["id"]):
                if row["id"] in DIVERGENT_IDS:
                    continue  # covered by test_non_ascii_name_is_declared_divergence
                expected = row["outcome"]
                if "threw" in expected:
                    with self.assertRaises(Exception):
                        self._run(row)
                    continue
                actual = self._run(row)
                self.assertEqual(strip(actual), strip(dec(expected["value"])))

    def test_non_ascii_name_is_declared_divergence(self):
        row = next(r for r in self.rows if r["id"] in DIVERGENT_IDS)
        # The source returns an output (ICU order). The port fails closed on the name (D-HAR-1).
        self.assertIn("value", row["outcome"])
        with self.assertRaises(H.UnsupportedCollationError):
            self._run(row)

    def test_guard_sequences_match_source_exactly(self):
        for row in self.rows:
            if row["kind"] != "guard":
                continue
            with self.subTest(row=row["id"]):
                seq = row["input"]
                options = seq.get("options", UNDEFINED)
                if options is None:
                    with self.assertRaises(TypeError):
                        H.create_harness_trajectory_guard(None)
                    continue
                guard = H.create_harness_trajectory_guard(dec(options) if options is not UNDEFINED else UNDEFINED)
                steps = []
                for step in seq["steps"]:
                    action = dec(step["action"]) if "action" in step else UNDEFINED
                    try:
                        if step["op"] == "before":
                            steps.append({"value": guard.before_action(action)})
                        else:
                            guard.after_action(action, dec(step.get("result", UNDEFINED)))
                            steps.append({"value": None})
                    except H.HarnessGuardError as error:
                        steps.append({"threw": str(error)})
                self.assertEqual(steps, [{"value": s["value"]} if "value" in s else {"threw": s["threw"]} for s in row["outcome"]["steps"]])
                self.assertEqual(guard.snapshot(), row["outcome"]["snapshot"])

    def test_collation_order_of_printable_ascii_matches_node(self):
        collation = self.data["collation"]
        self.assertEqual(H._ICU_ASCII_ORDER, collation["printableAsciiSorted"])

    def test_collation_pairs_match_node_localecompare(self):
        bad = []
        for a, b, sign in self.data["collation"]["pairs"]:
            got = H.locale_compare(a, b)
            got = (got > 0) - (got < 0)
            if got != sign:
                bad.append((a, b, sign, got))
        self.assertEqual(bad, [])

    def test_guard_default_sequence_blocks_submit_without_post_mutation_observation(self):
        row = next(r for r in self.rows if r["id"] == "guard-default-sequence")
        self.assertIn("harness guard: post-mutation observation is required before submit",
                      [s.get("threw") for s in row["outcome"]["steps"]])

    def test_default_policy_is_deny_all(self):
        row = next(r for r in self.rows if r["id"] == "no-policy-default-deny")
        self.assertEqual(row["outcome"]["value"]["repository"]["selectedFiles"], [])
        self.assertEqual(self._run(row)["repository"]["selectedFiles"], [])


if __name__ == "__main__":
    unittest.main()
