"""Replays the OpenCode runtime rebuild and OpenCode probe recorded from smag-governance/src.

* tests/fixtures/runtime_rebuild_parity.json: rebuild of the task payload for codex and opencode, validation of
  transitions (including JavaScript strict equality: true is not 1, 1000 is not "1000"), and rejected inputs.
* tests/fixtures/executor_discovery_opencode_parity.json: the OpenCode version probe run against stub executables
  found through PATH (ready, non-zero exit, missing).
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.executor_discovery import probe_external_executor  # noqa: E402
from smag_rex.runtime_rebuild import (  # noqa: E402
    RuntimeRebuildError,
    rebuild_runtime_task_payload,
    strict_equal,
    validate_runtime_task_payload_transition,
)

REBUILD = json.loads((ROOT / "tests" / "fixtures" / "runtime_rebuild_parity.json").read_text(encoding="utf-8"))
PROBE = json.loads((ROOT / "tests" / "fixtures" / "executor_discovery_opencode_parity.json").read_text(encoding="utf-8"))


def _json(value):
    return json.loads(json.dumps(value))


class RuntimeRebuildParityTests(unittest.TestCase):
    def test_rebuild_and_transition_rows(self):
        for row in REBUILD["rows"]:
            with self.subTest(row["id"]):
                inp = row["input"]
                if row["id"].startswith("rebuild-"):
                    try:
                        value = {"kind": "resolved", "value": rebuild_runtime_task_payload(inp["current"], inp["task"])}
                    except (RuntimeRebuildError, TypeError) as error:
                        value = {"kind": "rejected", "message": str(error)}
                    self.assertEqual(_json(value), row["outcome"])
                else:
                    value = validate_runtime_task_payload_transition(inp["before"], inp["after"], inp["task"])
                    self.assertEqual({"kind": "resolved", "value": value}, row["outcome"])

    def test_strict_equality_distinguishes_javascript_types(self):
        self.assertFalse(strict_equal(True, 1))
        self.assertFalse(strict_equal(1000, "1000"))
        self.assertTrue(strict_equal(1, 1.0))
        self.assertFalse(strict_equal(None, 0))


class OpenCodeProbeParityTests(unittest.TestCase):
    def test_probe_against_stub_executables(self):
        import asyncio

        for row in PROBE["rows"]:
            with self.subTest(row["id"]):
                stub_dir = ROOT / "tests" / "fixtures" / "executor_stubs" / row["path"].split("/")[-1]
                result = asyncio.run(probe_external_executor("opencode", env={"PATH": str(stub_dir)}))
                expected = row["outcome"]
                self.assertEqual(result.get("status"), expected["status"])
                self.assertEqual(result.get("version"), expected["version"])
                self.assertEqual(result.get("reason"), expected["reason"])


if __name__ == "__main__":
    unittest.main()
