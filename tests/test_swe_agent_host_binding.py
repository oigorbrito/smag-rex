"""SWE-agent runtime adapter bound to the process host (SweAgentHost), end to end.

The host runs for real: git, the source stub, and a stand-in entry point (tests/fixtures/swe_agent_fake_python.py).
What is tested here is the binding: the adapter's contract reaches the host, a submitted patch is applied to the
workspace through the capability boundary, cancel() stops the entry point, and a failed entry point is FAILED.
Not verified: a real SWE-agent run (UNKNOWN_EXTERNAL; needs the agent, Docker and Ollama).
"""

import asyncio
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.swe_agent_adapter import create_swe_agent_host_runtime_adapter  # noqa: E402
from smag_rex.swe_agent_host import default_spawn_sync  # noqa: E402

FAKE_PY = ROOT / "tests" / "fixtures" / "swe_agent_fake_python.py"
SOURCE_STUB = ROOT / "tests" / "fixtures" / "swe_agent_source_stub"
PATCH = "diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-hello\n+HELLO\n"
HARNESS = {"repository": {"selectedFiles": [{"path": "a.txt"}]}}


class _Signal:
    aborted = False


class _Docker:
    """Spawn stand-in for readiness only: docker reports a daemon that is down; everything else is real."""

    def __call__(self, command, args, **kwargs):
        if command == "docker":
            return {"status": 1, "stdout": "", "stderr": "Cannot connect to the Docker daemon", "error": None, "code": None}
        return default_spawn_sync(command, args, **kwargs)


def _entry(tmp: Path) -> Path:
    wrapper = tmp / "fake-swe"
    wrapper.write_text(f'#!/bin/sh\nexec python3 {FAKE_PY} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    return wrapper


class SweAgentHostBindingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="swe-binding-"))
        self.workspace = self.tmp / "workspace"
        self.workspace.mkdir()
        (self.workspace / "a.txt").write_text("hello\n", encoding="utf-8")
        self.wrapper = _entry(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _env(self, mode: str, patch: str = PATCH) -> dict:
        return {"SWEFAKE_MODE": mode, "SWEFAKE_LOG": str(self.tmp / "log"), "SWEFAKE_CAPTURE": "",
                "SWEFAKE_PATCH": patch}

    def _adapter(self, **host_options):
        return create_swe_agent_host_runtime_adapter(
            model="qwen2.5:7b", python=str(self.wrapper), source_root=str(SOURCE_STUB), **host_options
        )

    def _execute(self, adapter, *, cancel_after: float = 0.0):
        input_ = {"cwd": str(self.workspace), "task": "fix a.txt", "harness": HARNESS, "policy": {"allow": ["**"]},
                  "signal": _Signal()}

        async def go():
            await adapter.prepare({})
            await adapter.build({})
            if not cancel_after:
                return await adapter.execute(input_)
            task = asyncio.ensure_future(adapter.execute(input_))
            await asyncio.sleep(cancel_after)
            adapter.cancel("test")
            return await task

        return asyncio.run(go())

    def test_submitted_patch_is_applied_through_the_host(self):
        with mock.patch.dict(os.environ, self._env("submit-patch")):
            outcome = self._execute(self._adapter(spawn=default_spawn_sync))
        self.assertEqual(outcome["status"], "PASS", outcome)
        self.assertEqual(outcome["appliedFiles"], ["a.txt"])
        self.assertEqual((self.workspace / "a.txt").read_text(encoding="utf-8"), "HELLO\n")
        self.assertEqual(outcome["toolCalls"], ["smag_view", "smag_replace", "smag_view", "submit"])

    def test_cancel_stops_the_entry_point(self):
        with mock.patch.dict(os.environ, self._env("sleep")):
            outcome = self._execute(self._adapter(spawn=default_spawn_sync), cancel_after=0.3)
        self.assertEqual(outcome["status"], "CANCELLED", outcome)
        self.assertEqual((self.workspace / "a.txt").read_text(encoding="utf-8"), "hello\n", "cancelled run must not write")

    def test_failed_entry_point_is_failed_not_pass(self):
        with mock.patch.dict(os.environ, self._env("exit2")):
            outcome = self._execute(self._adapter(spawn=default_spawn_sync))
        self.assertEqual(outcome["status"], "FAILED", outcome)
        self.assertIn("boom", outcome["error"])
        self.assertEqual((self.workspace / "a.txt").read_text(encoding="utf-8"), "hello\n")

    def test_readiness_reports_the_host_block(self):
        async def go():
            adapter = self._adapter(spawn=_Docker())
            await adapter.prepare({})
            await adapter.build({})
            return await adapter.readiness({})

        result = asyncio.run(go())
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("Docker daemon", result["reason"])

    def test_model_is_required_by_the_host(self):
        async def go():
            adapter = create_swe_agent_host_runtime_adapter(model=None, python=str(self.wrapper), spawn=default_spawn_sync)
            await adapter.prepare({})

        with self.assertRaises(TypeError) as ctx:
            asyncio.run(go())
        self.assertEqual(str(ctx.exception), "SWE-agent process bridge requires model")


if __name__ == "__main__":
    unittest.main()
