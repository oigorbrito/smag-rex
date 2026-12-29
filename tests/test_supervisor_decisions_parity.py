"""Replays the supervisor decision modules recorded from smag-governance/src (ADR-0022).

* supervisor_completion_parity.json: evaluateSupervisorCompletion and applySupervisorCompletionDecision.
* supervisor_authority_parity.json: evaluateCapabilityGrant, deriveChildCapabilityGrant, resolveBudgetGate and
  evaluateDispatchAuthority. Dispatch rows pass the grant as the source's ``capabilityGrant`` key.
* supervisor_build_validation_parity.json: validateSupervisorDefinition; errors are compared by message, kind, field
  and name.
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.supervisor_decisions import (  # noqa: E402
    SupervisorDefinitionValidationError,
    apply_supervisor_completion_decision,
    derive_child_capability_grant,
    evaluate_capability_grant,
    evaluate_dispatch_authority,
    evaluate_supervisor_completion,
    resolve_budget_gate,
    validate_supervisor_definition,
)

FIX = ROOT / "tests" / "fixtures"
COMPLETION = json.loads((FIX / "supervisor_completion_parity.json").read_text(encoding="utf-8"))["rows"]
AUTHORITY = json.loads((FIX / "supervisor_authority_parity.json").read_text(encoding="utf-8"))["rows"]
BUILD = json.loads((FIX / "supervisor_build_validation_parity.json").read_text(encoding="utf-8"))["rows"]


class CompletionParityTests(unittest.TestCase):
    def test_completion_rows(self):
        for row in COMPLETION:
            input_value = None if row["input"] == "ABSENT" else row["input"]
            if row.get("eval") is not None:
                with self.subTest(row["id"], part="eval"):
                    self.assertEqual(evaluate_supervisor_completion(input_value, row["result"]), row["eval"]["value"])
            with self.subTest(row["id"], part="apply"):
                self.assertEqual(apply_supervisor_completion_decision(input_value, row["result"]), row["apply"]["value"])


class AuthorityParityTests(unittest.TestCase):
    def test_dispatch_and_grant_rows(self):
        for row in AUTHORITY:
            kind = row.get("kind")
            if kind == "derive":
                with self.subTest(row["id"]):
                    inp = row["input"]
                    self.assertEqual(derive_child_capability_grant(inp["parent"], inp["requested"]), row["value"]["value"])
            elif kind == "gate":
                with self.subTest(row["id"]):
                    self.assertEqual(resolve_budget_gate(row["input"]), row["value"]["value"])
            else:
                inp = row["input"]
                with self.subTest(row["id"], part="dispatch"):
                    self.assertEqual(
                        evaluate_dispatch_authority(
                            required_capabilities=inp.get("requiredCapabilities"),
                            capability_grant=inp.get("grant"),
                            budget=inp.get("budget"),
                        ),
                        row["eval"]["value"],
                    )
                with self.subTest(row["id"], part="capability"):
                    self.assertEqual(
                        evaluate_capability_grant(inp.get("requiredCapabilities"), inp.get("grant")),
                        row["capability"]["value"],
                    )


class BuildValidationParityTests(unittest.TestCase):
    def test_definition_rows(self):
        for row in BUILD:
            with self.subTest(row["id"]):
                expected = row["value"]
                try:
                    value = validate_supervisor_definition(row["input"], row["executor"], parent_env={})
                except SupervisorDefinitionValidationError as error:
                    self.assertIn("error", expected)
                    self.assertEqual(
                        {"name": error.name, "message": str(error), "kind": error.kind, "field": error.field},
                        expected["error"],
                    )
                else:
                    self.assertEqual(value, expected["value"])


if __name__ == "__main__":
    unittest.main()
