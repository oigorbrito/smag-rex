"""Invocation of the codex and opencode executors through the process adapter, against stub executables.

The stubs in tests/fixtures/executor_stubs/argv-ok print each argument and the SMAG_TASK and SMAG_MAX_TURNS values they
receive. They prove the command line and environment the port builds; they do not run the real executors, which are
not installed here (UNKNOWN_EXTERNAL).
"""

import asyncio
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from smag_rex.smag_core import build_executor_runtime, build_operational_executor_adapter as build_process_executor_adapter

STUBS = Path(__file__).parent / "fixtures" / "executor_stubs"


def _run(executor_id, command, task, config=None, cwd=None):
    executor = {"id": executor_id, "version": "0.0.0-stub", "command": command}
    runtime = build_executor_runtime(executor, task, config or {})

    async def scenario():
        adapter = build_process_executor_adapter(executor, runtime)
        await adapter.prepare({})
        await adapter.build({})
        return await adapter.execute({"cwd": cwd, "timeoutMs": 10000})

    return asyncio.run(scenario())


@unittest.skipUnless(sys.platform.startswith("linux") or sys.platform == "darwin", "POSIX stub executables")
class ExecutorInvocationTest(unittest.TestCase):
    def setUp(self):
        self.cwd = tempfile.mkdtemp(prefix="exec-inv-")
        self.addCleanup(shutil.rmtree, self.cwd, ignore_errors=True)

    def test_codex_receives_exec_and_task(self):
        out = _run("codex", str(STUBS / "argv-ok" / "codex"), "fix the bug", {"maxTurns": 4}, self.cwd)
        self.assertEqual(out["status"], "PASS", out)
        stdout = out.get("stdout", "")
        self.assertIn("arg=exec\n", stdout)
        self.assertIn("arg=fix the bug\n", stdout)
        self.assertIn("SMAG_TASK=fix the bug\n", stdout)
        self.assertIn("SMAG_MAX_TURNS=4\n", stdout)

    def test_opencode_receives_run_and_task(self):
        out = _run("opencode", str(STUBS / "argv-ok" / "opencode"), "add docs", {}, self.cwd)
        self.assertEqual(out["status"], "PASS", out)
        stdout = out.get("stdout", "")
        self.assertIn("arg=run\n", stdout)
        self.assertIn("arg=add docs\n", stdout)
        self.assertIn("SMAG_MAX_TURNS=\n", stdout)  # no maxTurns configured: the variable is empty

    def test_nonzero_exit_is_not_a_pass(self):
        out = _run("codex", str(STUBS / "nonzero" / "codex"), "t", {}, self.cwd)
        self.assertEqual(out["status"], "FAILED", out)

    def test_missing_executable_is_not_a_pass(self):
        out = _run("codex", str(STUBS / "missing" / "codex-does-not-exist"), "t", {}, self.cwd)
        self.assertEqual(out["status"], "FAILED", out)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(sys.platform.startswith("linux") or sys.platform == "darwin", "POSIX stub executables")
class ExecutorCancellationTest(unittest.TestCase):
    def test_cancel_stops_the_child_and_is_not_a_pass(self):
        import time
        tmp = tempfile.mkdtemp(prefix="exec-cancel-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        executor = {"id": "codex", "version": "0.0.0-stub", "command": str(STUBS / "sleep-ok" / "codex")}
        runtime = build_executor_runtime(executor, "t", {})

        async def scenario():
            adapter = build_process_executor_adapter(executor, runtime)
            await adapter.prepare({})
            await adapter.build({})
            task = asyncio.ensure_future(adapter.execute({"cwd": tmp, "timeoutMs": 60000}))
            await asyncio.sleep(0.3)
            adapter.cancel("operator requested")
            return await asyncio.wait_for(task, timeout=10)

        started = time.monotonic()
        out = asyncio.run(scenario())
        self.assertLess(time.monotonic() - started, 10)
        self.assertNotEqual(out["status"], "PASS", out)
