"""Replays the startup readiness barrier and executable resolution recorded from smag-governance/src.

tests/fixtures/startup_readiness_parity.json:
* probe rows: the runtime and workspace checks, the readiness argument choice, the request sent to the process runner
  (recorded through a stub runProcess) and the READY / failure reasons. Workspace paths are stored as <WS>; the test
  creates a real directory and file and substitutes them.
* resolveExecutable rows: POSIX and Windows PATH lookup with a stubbed file system.

Declared divergence: the executor id "constructor" resolves through Object.prototype in the source (see the
``prototype-key`` test). The port treats it as an unknown executor.
"""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.startup_readiness import create_executor_readiness_probe, resolve_executable  # noqa: E402

DOC = json.loads((ROOT / "tests" / "fixtures" / "startup_readiness_parity.json").read_text(encoding="utf-8"))


def _subst(value, ws):
    if isinstance(value, str):
        return value.replace("<WS>", ws)
    if isinstance(value, list):
        return [_subst(v, ws) for v in value]
    if isinstance(value, dict):
        return {k: _subst(v, ws) for k, v in value.items()}
    return value


def _js_json(value, expected):
    """Keep a field when the recording has it (JavaScript null is None here); drop it when the recording omits it
    (JavaScript undefined is absent from JSON)."""
    return {k: v for k, v in value.items() if v is not None or k in expected}


def _stub(files):
    present = set(files)

    async def exists(path):
        return path in present

    return exists


class ReadinessParityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = str(Path(self._tmp.name).resolve())
        Path(self.ws, "file.txt").write_text("x", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _run_probe_row(self, row):
        inp = _subst(row["input"], self.ws)
        calls = []
        run_result = row.get("runResult", {"ok": False, "kind": "exit", "stdout": "", "stderr": ""})

        async def run(request):
            calls.append(request)
            return run_result

        options = inp.get("options", {})
        probe = create_executor_readiness_probe(
            run_process=run,
            timeout_ms=options.get("timeoutMs", 5000),
            platform=options.get("platform", "linux"),
            parent_env=options.get("parentEnv", {}),
            file_exists=_stub(inp.get("files", [])),
        )
        value = asyncio.run(probe({
            "input": {"targetWorkspace": inp["input"]["targetWorkspace"], "runtime": inp["input"].get("runtime")},
            "executor": inp.get("executor"),
        }))
        return value, calls

    def test_probe_rows(self):
        for row in DOC["rows"]:
            if "runResult" not in row:
                continue
            if row["id"] == "constructor-prototype-key-defect":
                continue
            with self.subTest(row["id"]):
                value, calls = self._run_probe_row(row)
                expected = _subst(row["outcome"]["value"], self.ws)
                self.assertEqual(_js_json(value, expected), expected)
                self.assertEqual(calls, _subst(row["calls"], self.ws))

    def test_prototype_key_is_treated_as_unknown(self):
        """Source defect kept as evidence: it invokes the process with args = <function>.

        The port never runs unknown ids with version arguments, so it falls back to resolution only.
        """
        row = next(r for r in DOC["rows"] if r["id"] == "constructor-prototype-key-defect")
        self.assertEqual(row["calls"][0]["args"], "<function>")
        value, calls = self._run_probe_row(row)
        self.assertEqual(calls, [])
        self.assertEqual(value, {"ok": True, "kind": "resolved", "command": "/usr/bin/x"})

    def test_workspace_rows_use_real_paths(self):
        for row_id in ("workspace-missing", "workspace-is-file"):
            row = next(r for r in DOC["rows"] if r["id"] == row_id)
            with self.subTest(row_id):
                inp = _subst(row["input"], self.ws)
                if row_id == "workspace-is-file":
                    inp["input"]["targetWorkspace"] = str(Path(self.ws, "file.txt"))
                probe = create_executor_readiness_probe(run_process=None, file_exists=_stub([]))
                value = asyncio.run(probe({"input": {"targetWorkspace": inp["input"]["targetWorkspace"], "runtime": inp["input"]["runtime"]}, "executor": inp.get("executor")}))
                expected = _subst(row["outcome"]["value"], self.ws)
                if row_id == "workspace-is-file":
                    expected = {"ok": False, "reason": "target workspace is not a directory: " + str(Path(self.ws, "file.txt"))}
                self.assertEqual(value, expected)

    def test_resolve_rows(self):
        for row in DOC["rows"]:
            if row.get("kind") != "resolveExecutable":
                continue
            with self.subTest(row["id"]):
                inp = row["input"]
                options = inp["options"]
                value = asyncio.run(resolve_executable(
                    inp["command"],
                    platform=options.get("platform"),
                    env=options.get("env"),
                    file_exists=_stub(options.get("files", [])),
                ))
                self.assertEqual({"kind": "resolved", "value": value}, row["outcome"])


if __name__ == "__main__":
    unittest.main()
