"""Parity for null and non-array policy inputs (fixture: tests/fixtures/path_policy_null_parity.json).

Declared divergence D-PP-1: for a null policy the source throws; the port treats None as an empty policy. The source's
outcome stays in the fixture as evidence. Under the port, both evaluate and isIgnored return default-deny / not-ignored.
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.path_policy import PolicyError, compile_path_policy, evaluate_path_policy, is_ignored_path  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "path_policy_null_parity.json"


class PathPolicyNullParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = {row["id"]: row for row in json.loads(FIXTURE.read_text())["rows"]}

    def test_null_and_missing_lists_compile_to_empty_as_in_source(self):
        for case_id in ("null-allow", "undefined-allow", "list-policy"):
            with self.subTest(case=case_id):
                row = self.rows[case_id]
                compiled = compile_path_policy(row["input"])
                self.assertEqual({"allow": [p.raw for p in compiled.allow], "deny": [p.raw for p in compiled.deny],
                                  "overrides": [p.raw for p in compiled.overrides], "ignore": [p.raw for p in compiled.ignore]},
                                 row["compiled"])
                self.assertEqual(evaluate_path_policy("src/a.ts", row["input"]).allowed, row["evaluate"])
                self.assertEqual(is_ignored_path("src/a.ts", row["input"]), row["ignored"])

    def test_null_allow_is_accepted_not_rejected(self):
        # Before this fix, {"allow": null} raised PolicyError while the source accepts it.
        compiled = compile_path_policy({"allow": None})
        self.assertEqual(compiled.allow, ())

    def test_null_deny_and_ignore_with_allow_match_source(self):
        row = self.rows["null-deny-and-ignore"]
        compiled = compile_path_policy(row["input"])
        self.assertEqual([p.raw for p in compiled.allow], row["compiled"]["allow"])
        self.assertTrue(evaluate_path_policy("src/a.ts", row["input"]).allowed)

    def test_non_array_and_empty_pattern_still_throw_like_source(self):
        for case_id in ("allow-not-array", "allow-empty-string-pattern"):
            with self.subTest(case=case_id):
                with self.assertRaises(PolicyError):
                    compile_path_policy(self.rows[case_id]["input"])

    def test_declared_divergence_null_policy_is_default_deny(self):
        # The source throws (see fixture). The port must not allow anything for a null policy.
        self.assertIn("threw", self.rows["null-policy"])
        self.assertFalse(evaluate_path_policy("src/a.ts", None).allowed)


if __name__ == "__main__":
    unittest.main()
