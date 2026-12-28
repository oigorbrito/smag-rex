"""Replays the SWE-agent bridge scenarios recorded from smag-governance/src/swe-agent-process-bridge.mjs.

Fixtures (tests/fixtures/):
- swe_agent_bridge_parity.json: outcomes and invocation counts recorded from the JavaScript original, which ran
  against a stand-in entry point (swe_agent_fake_python.py) and a stub trajectory (swe_agent_source_stub/).
- swe_agent_capture_submit.json: the run configuration and bundle files the original wrote for a submit run.

Not verified here: a real SWE-agent run. The stand-in entry point replaces the agent; the configuration and
the bundle are what is compared.
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smagx.swe_agent_host import SweAgentHost, default_spawn_sync  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
FIXTURE = FIXTURES / "swe_agent_bridge_parity.json"
CAPTURE_SUBMIT = FIXTURES / "swe_agent_capture_submit.json"
FAKE_PY = FIXTURES / "swe_agent_fake_python.py"
SOURCE_STUB = FIXTURES / "swe_agent_source_stub"
SNAPSHOT = {"files": [{"path": "a.txt", "content": "hello\n"}]}


class CannedSpawn:
    """Answers docker and ollama from a table; git and the entry point run for real."""

    def __init__(self, table: dict) -> None:
        self.table = table

    def __call__(self, command, args, **kwargs):
        if command in self.table:
            entry = self.table[command]
            return {"status": entry["status"], "stdout": entry["stdout"], "stderr": entry["stderr"],
                    "error": entry["error"], "code": None}
        return default_spawn_sync(command, args, **kwargs)


class _Signal:
    def __init__(self) -> None:
        self.aborted = False


def _entry_wrapper(tmp: Path) -> Path:
    wrapper = tmp / "fake-swe"
    wrapper.write_text(f'#!/bin/sh\nexec python3 {FAKE_PY} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


def _env_for(mode: str, log: Path, capture: Path) -> dict:
    return {"SWEFAKE_MODE": mode, "SWEFAKE_LOG": str(log), "SWEFAKE_CAPTURE": str(capture)}


def _invocations(log: Path) -> int:
    return len([line for line in log.read_text(encoding="utf-8").splitlines() if line]) if log.exists() else 0


class SweAgentReadinessParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.by_id = {s["id"]: s for s in json.loads(FIXTURE.read_text(encoding="utf-8"))["scenarios"]}

    def _readiness(self, scenario_id: str) -> dict:
        scenario = self.by_id[scenario_id]
        table = scenario["input"]["table"]
        spawn = CannedSpawn(table)
        host = SweAgentHost(model=scenario["input"]["model"], spawn=spawn, source_root=str(SOURCE_STUB))
        return host.readiness()

    def _assert_source(self, scenario_id: str) -> None:
        recorded = self.by_id[scenario_id]["outcome"]["value"]
        self.assertEqual(self._readiness(scenario_id), recorded, scenario_id)

    def test_docker_missing(self):
        self._assert_source("readiness-docker-missing")

    def test_docker_down(self):
        self._assert_source("readiness-docker-down")

    def test_ollama_missing(self):
        self._assert_source("readiness-ollama-missing")

    def test_model_absent(self):
        self._assert_source("readiness-model-absent")

    def test_ready(self):
        self._assert_source("readiness-ready")

    def test_prefix_substring_follows_declared_divergence(self):
        scenario = self.by_id["readiness-prefix-substring-false-positive"]
        self.assertEqual(self._readiness("readiness-prefix-substring-false-positive"), scenario["divergence"]["portOutcome"]["value"])
        # The source's recorded answer stays in the fixture as evidence.
        self.assertEqual(scenario["outcome"]["value"]["status"], "READY")


class SweAgentExecuteParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.by_id = {s["id"]: s for s in json.loads(FIXTURE.read_text(encoding="utf-8"))["scenarios"]}
        cls.capture_submit = json.loads(CAPTURE_SUBMIT.read_text(encoding="utf-8"))

    def _run(self, mode: str, *, cancel_after_s: float = 0.0, pre_abort: bool = False, snapshot=SNAPSHOT, after_return_cancel: bool = False):
        tmp = Path(tempfile.mkdtemp(prefix="swe-port-"))
        try:
            log = tmp / "invocations.log"
            capture = tmp / "capture.json"
            wrapper = _entry_wrapper(tmp)
            signal = _Signal()
            if pre_abort:
                signal.aborted = True
            timer = None
            # The host copies the environment when it is created, so it must be created inside the patch.
            with mock.patch.dict(os.environ, _env_for(mode, log, capture)):
                host = SweAgentHost(model="qwen2.5:7b", python=str(wrapper), source_root=str(SOURCE_STUB), spawn=default_spawn_sync)
                if cancel_after_s and not after_return_cancel:
                    timer = threading.Timer(cancel_after_s, host.cancel)
                    timer.start()
                try:
                    value = host.execute(task="fix a.txt", workspace_snapshot=snapshot, signal=signal)
                    outcome = {"kind": "resolved", "value": value}
                except Exception as error:  # noqa: BLE001 - compared by message
                    outcome = {"kind": "rejected", "message": str(error)}
            if timer is not None:
                timer.cancel()
            if after_return_cancel:
                host.cancel()
            if isinstance(outcome.get("value"), dict):
                outcome["value"].pop("sessionId", None)
            captured = json.loads(capture.read_text(encoding="utf-8")) if capture.exists() else None
            return outcome, _invocations(log), captured
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _assert_recorded(self, scenario_id: str, **kwargs):
        scenario = self.by_id[scenario_id]
        outcome, invocations, _ = self._run(scenario["input"]["mode"] if "mode" in scenario["input"] else "submit", **kwargs)
        self.assertEqual(outcome, scenario["outcome"], scenario_id)
        self.assertEqual(invocations, scenario["invocations"], f"{scenario_id}: invocations")

    def test_submit_matches_recorded_outcome(self):
        self._assert_recorded("execute-submit")

    def test_exit_error_matches_recorded_outcome(self):
        self._assert_recorded("execute-exit-error")

    def test_no_trajectory_matches_recorded_outcome(self):
        self._assert_recorded("execute-no-trajectory")

    def test_rejects_empty_snapshot(self):
        self._assert_recorded("execute-rejects-empty-snapshot", snapshot={"files": []})

    def test_cancel_after_return_is_a_no_op_as_in_source(self):
        # In the source, cancel() cannot run while spawnSync blocks; it fires after the run returned.
        outcome, invocations, _ = self._run("sleep", after_return_cancel=True)
        scenario = self.by_id["execute-cancel-during-run-is-ignored"]
        self.assertEqual(outcome, scenario["outcome"])
        self.assertEqual(invocations, scenario["invocations"])

    def test_abort_before_start_still_runs_as_recorded(self):
        # Recorded defect: the source runs the entry point even when the signal is already aborted.
        outcome, invocations, _ = self._run("submit", pre_abort=True)
        scenario = self.by_id["execute-abort-before-start-still-runs"]
        self.assertEqual(outcome, scenario["outcome"])
        self.assertEqual(invocations, 1)

    def test_run_configuration_and_bundle_match_original(self):
        _, _, produced = self._run("submit")
        self.assertIsNotNone(produced, "the entry point must have written the capture")
        self.assertEqual(produced["bundleFiles"], self.capture_submit["bundleFiles"])
        self.assertEqual(produced["config"], self.capture_submit["config"])


class SweAgentKnownDefectTests(unittest.TestCase):
    """Desired behaviour that the port does not yet have. Expected failures document the defects."""

    @unittest.expectedFailure
    def test_cancel_from_another_thread_stops_the_run_early(self):
        started = time.monotonic()
        outcome, _, _ = SweAgentExecuteParityTests._run(SweAgentExecuteParityTests(), "sleep", cancel_after_s=0.3)
        elapsed = time.monotonic() - started
        self.assertEqual(outcome["value"]["exitStatus"], "cancelled")
        self.assertLess(elapsed, 1.2, "a cancelled run must not wait for the entry point to finish")

    @unittest.expectedFailure
    def test_abort_before_start_does_not_spawn(self):
        _, invocations, _ = SweAgentExecuteParityTests._run(SweAgentExecuteParityTests(), "submit", pre_abort=True)
        self.assertEqual(invocations, 0)


if __name__ == "__main__":
    unittest.main()
