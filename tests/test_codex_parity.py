"""Replays the Codex isolation provider and the Codex executor probe recorded from smag-governance/src.

* tests/fixtures/codex_isolation_parity.json: prepare() cases, runtime argument shaping, verification matching and the
  pure helpers.
* tests/fixtures/executor_discovery_codex_parity.json: the Codex probe run against real stub executables found through
  PATH (ready, non-zero exit, missing, not executable), plus the probe invocation and version-line helpers.
  Stub paths are stored as <STUBS> and replaced with the checkout's stub directory.
"""

import asyncio
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.codex_isolation import (  # noqa: E402
    create_codex_isolation_provider,
    is_codex_runtime,
    prepare_codex_runtime,
    validate_verification,
)
from smag_rex.executor_discovery import (  # noqa: E402
    build_probe_invocation,
    extract_semantic_version_line,
    probe_codex,
)

ISO = json.loads((ROOT / "tests" / "fixtures" / "codex_isolation_parity.json").read_text(encoding="utf-8"))
PROBE = json.loads((ROOT / "tests" / "fixtures" / "executor_discovery_codex_parity.json").read_text(encoding="utf-8"))
STUBS = ROOT / "tests" / "fixtures" / "executor_stubs"


def _rows(doc, prefix=None):
    for row in doc["rows"]:
        if prefix is None or row["id"].startswith(prefix):
            yield row


class CodexIsolationParityTests(unittest.TestCase):
    def test_prepare_cases(self):
        for row in _rows(ISO):
            if row["kind"] != "prepare":
                continue
            with self.subTest(row["id"]):
                inp = row["input"]
                provider = create_codex_isolation_provider(platform=inp["platform"], verification=inp.get("verification"))
                requirement = inp.get("requirement") or {}
                result = asyncio.run(provider["prepare"]({"requirement": requirement, "runtime": inp["runtime"]}))
                self.assertEqual(json.loads(json.dumps({"kind": "resolved", "value": result})), row["outcome"])

    def test_helper_functions(self):
        for row in _rows(ISO):
            if row["kind"] != "fn":
                continue
            with self.subTest(row["id"]):
                if row["id"] == "prepare-rejects-non-codex":
                    with self.assertRaises(RuntimeError) as ctx:
                        prepare_codex_runtime({"command": "python3"}, {})
                    self.assertEqual({"kind": "rejected", "message": str(ctx.exception)}, row["outcome"])
                elif row["id"] == "prepare-codex-defaults":
                    value = prepare_codex_runtime({"command": "codex", "args": ["exec", "a"]})
                    self.assertEqual({"kind": "resolved", "value": value}, row["outcome"])
                elif row["id"].startswith("is-codex:"):
                    self.assertEqual({"kind": "resolved", "value": is_codex_runtime({"command": row["input"]})}, row["outcome"])
                elif row["id"].startswith("vv-"):
                    verification, context = row["input"]
                    value = validate_verification(verification, context)
                    self.assertEqual({"kind": "resolved", "value": value}, row["outcome"])


class CodexProbeParityTests(unittest.TestCase):
    def test_probe_against_stub_executables(self):
        for row in _rows(PROBE, "probe-"):
            with self.subTest(row["id"]):
                stub_dir = str(ROOT / "tests" / "fixtures" / "executor_stubs" / row["path"].split("/")[-1])
                result = asyncio.run(probe_codex("codex", env={"PATH": stub_dir}))
                expected = row["outcome"]
                self.assertEqual(result.get("status"), expected["status"])
                self.assertEqual(result.get("version"), expected["version"])
                self.assertEqual(result.get("reason"), expected["reason"])

    def test_invocation_and_version_helpers(self):
        for row in _rows(PROBE):
            if row.get("kind") == "fn" and row["id"].startswith("invocation-"):
                with self.subTest(row["id"]):
                    command, args, options = row["input"]
                    env = options.get("env")
                    value = build_probe_invocation(command, args, platform=options["platform"], env=env)
                    self.assertEqual(value, row["outcome"])
            if row.get("kind") == "fn" and row["id"].startswith("semver:"):
                with self.subTest(row["id"]):
                    self.assertEqual({"kind": "resolved", "value": extract_semantic_version_line(row["input"])}, row["outcome"])


if __name__ == "__main__":
    unittest.main()
