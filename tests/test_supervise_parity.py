"""Parity replay of supervise.mjs (ADR-0028).

Fixture: tests/fixtures/supervise_parity.json (31 scenarios; generator in tests/fixtures/supervise_generators/).
Each scenario runs the full supervisor flow with an injected runner, executor adapter and hooks, recorded from the source.

Excluded from comparison (the fixture records the lists; they depend on the host or on the run, not on the logic):
- timings; provenance; the staging and target absolute paths; baselineIdentity (commit heads, and fingerprints that
  differ by design: ADR-0002/0003); evidencePackage.provenance, reproductionManifest and totalDurationMs.
Everything else must match exactly: decisions, reasons, every stage, runtime projection, harness facts, the hook and
runner call sequences, and the target tree after the run (which shows promotion and rollback).
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.js_values import UNDEFINED  # noqa: E402
from smag_rex.supervise import supervise  # noqa: E402
from test_provenance_parity import dec  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "supervise_parity.json"
GIT_ID = ["-c", "user.name=smag", "-c", "user.email=smag@localhost"]


def strip(value):
    if isinstance(value, dict):
        return {k: strip(v) for k, v in value.items() if v is not UNDEFINED}
    if isinstance(value, list):
        return [strip(v) for v in value]
    return value


def project(result: dict, excluded_top: list, excluded_evidence: list) -> dict:
    out = copy.deepcopy(result)
    for key in excluded_top:
        out.pop(key, None)
    evidence = out.get("evidencePackage")
    if isinstance(evidence, dict):
        for key in excluded_evidence:
            evidence.pop(key, None)
    return out


def materialize(directory: str, tree: list) -> None:
    os.makedirs(directory, exist_ok=True)
    for entry in tree or []:
        full = os.path.join(directory, entry["path"])
        os.makedirs(os.path.dirname(full), exist_ok=True)
        Path(full).write_text(entry.get("content", ""), encoding="utf-8")


def init_git(directory: str) -> None:
    subprocess.run(["git", "init", "-q"], cwd=directory, check=True)
    subprocess.run(["git", *GIT_ID, "add", "-A"], cwd=directory, check=True)
    subprocess.run(["git", *GIT_ID, "commit", "-q", "-m", "base", "--allow-empty"], cwd=directory, check=True)


def list_files(directory: str) -> list:
    out = []
    for current, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for name in sorted(files):
            full = os.path.join(current, name)
            out.append([os.path.relpath(full, directory).replace(os.sep, "/"), Path(full).read_text(encoding="utf-8")])
    return sorted(out, key=lambda item: item[0])


class _Harness:
    """Injected runner, adapter and hooks for one scenario, mirroring the JavaScript generator."""

    def __init__(self, scenario: dict, target: str, staging: str):
        self.scenario = scenario
        self.target = target
        self.staging = staging
        self.hook_calls: list = []
        self.runner_calls: list = []
        self.executor_start_calls: list = []

    def _kind(self, cwd):
        if cwd == self.staging:
            return "staging"
        if cwd == self.target:
            return "target"
        return "other"

    async def run(self, payload: dict) -> dict:
        self.runner_calls.append({"command": payload.get("command"), "cwdKind": self._kind(payload.get("cwd"))})
        commands = self.scenario.get("options", {}).get("commands", {}) or {}
        default = {"ok": True, "kind": "exit", "code": 0, "stdout": "", "stderr": ""}
        return dict(commands.get(payload.get("command"), default))

    def adapter(self):
        spec = self.scenario.get("options", {}).get("executor")
        if spec is None:
            return None
        harness = self

        class Adapter:
            async def execute(self, params: dict) -> dict:
                harness.runner_calls.append({"adapter": True, "cwdKind": harness._kind(params.get("cwd"))})
                if spec.get("throw"):
                    raise RuntimeError(spec["throw"])
                for write in spec.get("writes", []):
                    full = os.path.join(params["cwd"], write["path"])
                    os.makedirs(os.path.dirname(full), exist_ok=True)
                    Path(full).write_text(write["content"], encoding="utf-8")
                return dict(spec.get("result", {"ok": True, "status": "PASS", "kind": "exit", "code": 0, "stdout": "", "stderr": ""}))

        return Adapter()

    def hook(self, name: str):
        spec = (self.scenario.get("hooks") or {}).get(name)
        if spec is None:
            return None
        harness = self

        async def fn(_result):
            harness.hook_calls.append(name)
            if spec.get("throw"):
                raise RuntimeError(spec["throw"])
            if spec.get("gitCommit"):
                subprocess.run(["git", *GIT_ID, "commit", "-q", "--allow-empty", "-m", spec["gitCommit"]],
                               cwd=harness.target, check=True)
            if spec.get("writeTarget"):
                full = os.path.join(harness.target, spec["writeTarget"]["path"])
                os.makedirs(os.path.dirname(full), exist_ok=True)
                Path(full).write_text(spec["writeTarget"]["content"], encoding="utf-8")

        return fn

    def start_recorder(self):
        if not self.scenario.get("options", {}).get("recordExecutorStart"):
            return None

        def record(args: dict) -> None:
            self.executor_start_calls.append({"command": args.get("command"), "args": args.get("args"),
                                              "cwdKind": self._kind(args.get("cwd"))})

        return record


class SuperviseParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(FIX.read_text())
        cls.tmp = tempfile.mkdtemp(prefix="smag-rex-supervise-")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run_row(self, row: dict):
        scenario = row["input"]
        base = os.path.join(self.tmp, row["id"])
        target = os.path.join(base, "target")
        staging = os.path.join(base, "staging")
        materialize(target, (scenario.get("target") or {}).get("tree"))
        os.makedirs(staging, exist_ok=True)
        if (scenario.get("target") or {}).get("git"):
            init_git(target)

        harness = _Harness(scenario, target, staging)
        raw = scenario["input"]
        input_ = dict(dec(raw))
        if "targetWorkspace" not in raw:
            input_["targetWorkspace"] = target
        if "stagingRoot" not in raw:
            input_["stagingRoot"] = staging
        if scenario.get("hooks"):
            input_["hooks"] = {"beforeStagingAcceptance": harness.hook("beforeStagingAcceptance"),
                               "beforePromotion": harness.hook("beforePromotion")}
        options = {
            "runProcess": harness.run,
            "executorAdapter": harness.adapter(),
            "approvalNow": 1700000000000,
            "onExecutorStart": harness.start_recorder(),
        }
        try:
            result = asyncio.run(supervise(input_, options))
        except Exception as error:  # noqa: BLE001 - parity compares the fact of a throw
            return {"threw": str(error)}, harness
        return result, harness

    def test_every_scenario_matches_the_source(self):
        excluded_top = self.data["excluded"]["top"]
        excluded_evidence = self.data["excluded"]["evidence"]
        for row in self.data["rows"]:
            with self.subTest(row=row["id"]):
                result, harness = self._run_row(row)
                expected = row["outcome"]
                if "threw" in expected:
                    self.assertIn("threw", result, "source threw but the port returned a result")
                    continue
                self.assertNotIn("threw", result, f"port threw: {result.get('threw')}")
                actual = strip(project(result, excluded_top, excluded_evidence))
                self.assertEqual(actual, strip(dec(expected["value"])))
                self.assertEqual(harness.hook_calls, row["hookCalls"])
                self.assertEqual(harness.runner_calls, row["runnerCalls"])
                self.assertEqual(harness.executor_start_calls, row["executorStartCalls"])
                self.assertEqual(list_files(harness.target), row["targetAfter"])

    def test_missing_target_and_missing_staging_root_throw_as_in_source(self):
        for case_id in ("missing-target-throws", "staging-root-missing-throws"):
            with self.subTest(case=case_id):
                row = next(r for r in self.data["rows"] if r["id"] == case_id)
                self.assertIn("threw", row["outcome"])
                result, _ = self._run_row(row)
                self.assertIn("threw", result)

    def test_declared_fixture_rows_cover_each_terminal_decision(self):
        decisions = {r["outcome"]["value"]["finalDecision"] for r in self.data["rows"] if "value" in r["outcome"]}
        for expected in ("PASS", "BLOCKED", "BLOCKED_DEPENDENCY", "BLOCKED_BASE_DRIFT", "RUNTIME_FAILED",
                         "FAILED_ACCEPTANCE", "INTERNAL_FAILURE", "PENDING_APPROVAL"):
            self.assertIn(expected, decisions)

    def test_promotion_writes_the_target_and_rollback_restores_it(self):
        promoted = next(r for r in self.data["rows"] if r["id"] == "executor-promotes-non-git")
        result, harness = self._run_row(promoted)
        self.assertEqual(result["finalDecision"], "PASS")
        self.assertEqual(list_files(harness.target), [["a.ts", "new"], ["src/new.ts", "function n(){}"]])

        rolled = next(r for r in self.data["rows"] if r["id"] == "target-acceptance-fails-rolls-back")
        result, harness = self._run_row(rolled)
        self.assertEqual(result["finalDecision"], "FAILED_ACCEPTANCE")
        self.assertEqual(result["rollbackResult"], {"status": "PASS"})
        self.assertEqual(list_files(harness.target), [["a.ts", "old"]])

    def test_staging_workspace_is_removed_after_every_run(self):
        leftovers = []
        for row in self.data["rows"]:
            if "threw" in row["outcome"]:
                continue
            result, _ = self._run_row(row)
            staging = result.get("stagingWorkspace")
            if staging and os.path.exists(staging):
                leftovers.append(staging)
        self.assertEqual(leftovers, [])

    def test_provenance_is_present_for_runs_that_reach_it(self):
        row = next(r for r in self.data["rows"] if r["id"] == "dry-run-pass")
        result, _ = self._run_row(row)
        self.assertIn("harness", result["provenance"])
        self.assertIn("environment", result["provenance"])


if __name__ == "__main__":
    unittest.main()
