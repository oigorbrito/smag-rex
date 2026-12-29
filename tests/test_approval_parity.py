"""Parity replay of smag-governance/src/approval.mjs.

Fixture: tests/fixtures/approval_parity.json (55 rows recorded from the source by
tests/fixtures/approval_generators/gen-approval.mjs). Declared divergences (ADR-0024) are listed in DIVERGENCES: the
source's outcome stays in the fixture as evidence, and the port's fail-closed outcome is asserted.
"""

from __future__ import annotations

import json
import os
import math
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from smag_rex import approval as A  # noqa: E402
from smag_rex.provenance import UNDEFINED  # noqa: E402
from test_provenance_parity import dec  # noqa: E402  (tests/ is on sys.path under discover)

FIX = Path(__file__).parent / "fixtures" / "approval_parity.json"

# id -> (source status, port status). The fixture records the source outcome; the port's outcome is asserted.
DIVERGENCES = {
    "ev-dateparse-rfc2822": ("APPROVED", "BLOCK"),
}


def _strip_undefined(value):
    if isinstance(value, dict):
        return {k: _strip_undefined(v) for k, v in value.items() if v is not UNDEFINED}
    if isinstance(value, list):
        return [_strip_undefined(v) for v in value]
    return value


def _source_value(encoded):
    """Source output with JavaScript undefined restored as UNDEFINED, so the comparison is key-exact."""
    return dec(encoded)


class ApprovalParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = json.loads(FIX.read_text())["rows"]

    def test_every_row_matches_the_source_or_its_declared_divergence(self):
        # The fixture was recorded on a UTC host. Pin the zone for the run instead of skipping the row on other hosts,
        # so the local-time row is always checked (and the result does not depend on the machine's time zone).
        previous = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        try:
            for row in self.rows:
                with self.subTest(row=row["id"]):
                    self._check_row(row)
        finally:
            if previous is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous
            time.tzset()

    def _check_row(self, row):
        op = row["op"]
        case = row["input"]
        source = row["outcome"]
        if op == "context":
            if "error" in source:
                with self.assertRaises(A.ApprovalError):
                    A.create_approval_context(dec(case["input"]))
                return
            actual = A.create_approval_context(dec(case["input"]))
            self.assertEqual(_strip_undefined(actual), _strip_undefined(_source_value(source["value"])))
            return
        if op == "evaluate":
            options = dec(case["options"]) if "options" in case else {}
            if "error" in source:
                with self.assertRaises(A.ApprovalError):
                    A.evaluate_durable_approval(dec(case["approval"]), dec(case["context"]), options)
                return
            actual = A.evaluate_durable_approval(dec(case["approval"]), dec(case["context"]), options)
            expected = _source_value(source["value"])
            if row["id"] in DIVERGENCES:
                source_status, port_status = DIVERGENCES[row["id"]]
                self.assertEqual(expected["status"], source_status, "source outcome changed")
                self.assertEqual(actual["status"], port_status)
                return
            self.assertEqual(_strip_undefined(actual), _strip_undefined(expected))
            return
        if op == "grant":
            if "error" in source:
                with self.assertRaises(A.ApprovalError):
                    A.build_approval_grant(dec(case["input"]))
                return
            actual = A.build_approval_grant(dec(case["input"]))
            self.assertEqual(_strip_undefined(actual), _strip_undefined(_source_value(source["value"])))
            return
        if op == "binding":
            self.assertEqual(A.approval_binding_id(dec(case["context"])), source["value"])
            return
        raise AssertionError(op)

    def test_declared_divergence_is_fail_closed_and_recorded(self):
        for row_id, (source_status, port_status) in DIVERGENCES.items():
            self.assertEqual(source_status, "APPROVED")
            self.assertEqual(port_status, "BLOCK")
            self.assertIn(row_id, {r["id"] for r in self.rows})

    def test_date_parse_grammar_boundaries(self):
        self.assertEqual(A.js_date_parse("2025-12-31T00:00:00Z"), 1767139200000.0)
        self.assertEqual(A.js_date_parse("2025-12-31T24:00:00Z"), 1767225600000.0)
        self.assertTrue(math.isnan(A.js_date_parse("2025-12-31T24:00:01Z")))
        self.assertTrue(math.isnan(A.js_date_parse("2025-13-01T00:00:00Z")))
        self.assertTrue(math.isnan(A.js_date_parse("2025-12-31T00:00:60Z")))
        self.assertTrue(math.isnan(A.js_date_parse("+275761-09-13T00:00:00Z")))
        self.assertEqual(A.js_date_parse("+275760-09-13T00:00:00Z"), 8.64e15)
        self.assertEqual(A.js_date_parse("2025-12-31T00:00:00.1234Z"), 1767139200123.0)
        self.assertTrue(math.isnan(A.js_date_parse("2025-12-31 00:00:00Z")))  # divergence: not ES format

    def test_non_string_expires_is_coerced_like_string(self):
        ctx = {"workUnitId": "wu", "baselineHashSha256": "B", "policyHashSha256": "P"}
        grant = {"approvalId": "a", "approverIdentity": "w", "workUnitId": "wu", "baselineHashSha256": "B",
                 "policyHashSha256": "P", "approvedAt": "2020-01-01T00:00:00Z", "expiresAt": 5}
        result = A.evaluate_durable_approval({"required": True, "grant": grant}, ctx, {"now": 1767225600000})
        self.assertEqual(result["status"], "BLOCK")
        self.assertEqual(result["reason"], "approval expiresAt is invalid")


if __name__ == "__main__":
    unittest.main()
