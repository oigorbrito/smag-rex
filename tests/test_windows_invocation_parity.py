"""Replays the Windows invocation logic recorded from smag-governance/src/process.mjs.

* process_windows_resolution_parity.json: resolveWindowsRuntimeInvocation with a stubbed file system, and
  validateShellInvocation. Recorded in Node 24 on Linux; no Windows process runs.
* process_windows_runner_parity.json: the win32 branch of createProcessRunner, recorded with a recording spawn.
  Python compares the command selection that the runner would spawn (windows_runner_plan).

Environment values and the file system are supplied by the fixtures; nothing here touches a Windows machine.
"""

import asyncio
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.windows_invocation import (  # noqa: E402
    resolve_windows_runtime_invocation,
    validate_shell_invocation,
    windows_runner_plan,
)

RES = json.loads((ROOT / "tests" / "fixtures" / "process_windows_resolution_parity.json").read_text(encoding="utf-8"))
RUN = json.loads((ROOT / "tests" / "fixtures" / "process_windows_runner_parity.json").read_text(encoding="utf-8"))


def _stub(files):
    present = set(files)

    async def exists(path):
        return path in present

    return exists


class WindowsResolutionParityTests(unittest.TestCase):
    def test_resolution_rows(self):
        for row in RES["rows"]:
            if row["id"].startswith("shell-"):
                continue
            with self.subTest(row["id"]):
                inp = row["input"]
                value = asyncio.run(resolve_windows_runtime_invocation(
                    inp["command"], inp["args"], env=inp["env"], file_exists=_stub(inp["files"])
                ))
                self.assertEqual({"kind": "resolved", "value": value}, row["outcome"])

    def test_shell_validation_rows(self):
        for row in RES["rows"]:
            if not row["id"].startswith("shell-"):
                continue
            with self.subTest(row["id"]):
                inp = row["input"]
                value = validate_shell_invocation(inp["command"], inp["args"])
                self.assertEqual({"kind": "resolved", "value": value}, row["outcome"])


class WindowsRunnerParityTests(unittest.TestCase):
    def test_runner_command_selection(self):
        for row in RUN["rows"]:
            with self.subTest(row["id"]):
                inp = row["input"]
                plan = asyncio.run(windows_runner_plan(inp["command"], inp["args"], env={}))
                recorded = row["outcome"]
                if recorded["kind"] == "unsafe-shell-args":
                    self.assertEqual(plan["kind"], "unsafe-shell-args")
                    self.assertEqual(recorded["spawned"], [])
                else:
                    self.assertEqual(plan["kind"], "spawn")
                    self.assertEqual(
                        [{"command": plan["command"], "args": plan["args"], "shell": plan["shell"]}],
                        recorded["spawned"],
                    )


if __name__ == "__main__":
    unittest.main()
