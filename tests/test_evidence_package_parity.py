"""Parity replay of evidence-package.mjs and reproduction-manifest.mjs (ADR-0027).

Fixture: tests/fixtures/evidence_package_parity.json (49 rows; generator in tests/fixtures/evidence_generators/).
Each row records the source outcome for buildEvidencePackage and generateReproductionManifest. Equality is by value
(JavaScript undefined keys are omitted on both sides, as JSON output does), and the manifest hash is compared exactly,
because the source hashes undefined keys as the text "undefined".
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.evidence_package import build_evidence_package  # noqa: E402
from smag_rex.js_values import UNDEFINED  # noqa: E402
from smag_rex.reproduction_manifest import generate_reproduction_manifest  # noqa: E402
from test_provenance_parity import dec  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "evidence_package_parity.json"


def strip(value):
    if isinstance(value, dict):
        return {k: strip(v) for k, v in value.items() if v is not UNDEFINED}
    if isinstance(value, list):
        return [strip(v) for v in value]
    return value


def _inputs(case):
    result = dec(case["result"])
    input_ = dec(case["input"]) if "input" in case else UNDEFINED
    return result, input_


class EvidencePackageParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = json.loads(FIX.read_text())["rows"]

    def test_evidence_package_matches_source_for_every_row(self):
        for row in self.rows:
            with self.subTest(row=row["id"]):
                result, input_ = _inputs(row["input"])
                expected = row["evidence"]
                if "threw" in expected:
                    with self.assertRaises(Exception):
                        build_evidence_package(result, input_)
                    continue
                actual = build_evidence_package(result, input_)
                self.assertEqual(strip(actual), strip(dec(expected["value"])))

    def test_manifest_matches_source_value_and_exact_hash(self):
        for row in self.rows:
            with self.subTest(row=row["id"]):
                result, input_ = _inputs(row["input"])
                expected = row["manifest"]
                if "threw" in expected:
                    with self.assertRaises(Exception):
                        generate_reproduction_manifest(result, input_)
                    continue
                actual = generate_reproduction_manifest(result, input_)
                want = dec(expected["value"])
                self.assertEqual(actual["manifestHash"], want["manifestHash"])
                self.assertEqual(strip(actual["manifest"]), strip(want["manifest"]))

    def test_pass_stage_requires_execution_for_the_full_pass_row(self):
        row = next(r for r in self.rows if r["id"] == "full-pass")
        result, input_ = _inputs(row["input"])
        package = build_evidence_package(result, input_)
        for name, stage in package["stages"].items():
            if stage["result"] == "PASS":
                self.assertTrue(stage["executed"], name)

    def test_manifest_hash_distinguishes_undefined_from_the_string(self):
        # observedResult is undefined in this row. The source's stableStringify writes it unquoted.
        row = next(r for r in self.rows if r["id"] == "minimal-result")
        result, input_ = _inputs(row["input"])
        result.pop("finalDecision", None)
        with_undefined = generate_reproduction_manifest(result, input_)["manifestHash"]
        result["finalDecision"] = "undefined"
        as_string = generate_reproduction_manifest(result, input_)["manifestHash"]
        # Not equal: the source writes an undefined member as the bare text undefined, and a string as "undefined".
        self.assertNotEqual(with_undefined, as_string)


if __name__ == "__main__":
    unittest.main()
