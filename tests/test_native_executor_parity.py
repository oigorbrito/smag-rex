"""Replays the native executor recorded from smag-governance/src/native-executor.mjs.

Each scenario runs the Python CLI as a child process (``python -m smagx.native_executor``) in a fresh workspace with the
same files as the recording, against a scripted local Responses server with the same script. The recording was made
the same way with the Node CLI. The test compares exit code, stdout, stderr, every request the server received (method,
path, authorization, content type, body) and the workspace tree after the run.

Workspace paths in the recording are <WS>; they are replaced in the Python run's output before comparison.
"""

import http.server
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from smagx.provider_layer import normalize_cost, normalize_usage  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "native_executor_parity.json"
DOC = json.loads(FIXTURE.read_text(encoding="utf-8"))
BASE_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin"}


def _workspace(base: Path) -> Path:
    ws = Path(tempfile.mkdtemp(prefix="native-", dir=base))
    (ws / "sub").mkdir()
    (ws / "a.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    (ws / "sub" / "b.txt").write_text("bravo\n", encoding="utf-8")
    return ws


def _tree(root: Path, current: Path = None, out: list = None) -> list:
    current = root if current is None else current
    out = [] if out is None else out
    for name in sorted(p.name for p in current.iterdir()):
        full = current / name
        rel = full.relative_to(root).as_posix()
        if full.is_dir():
            out.append(rel + "/")
            _tree(root, full, out)
        else:
            out.append(rel + " = " + json.dumps(full.read_text(encoding="utf-8")))
    return out


def _replace_ws(value, ws: Path):
    """Replace this run's workspace path with the <WS> placeholder, everywhere in a JSON-able value."""
    text = json.dumps(value, ensure_ascii=False)
    return json.loads(text.replace(str(ws), "<WS>"))


class _Script(http.server.BaseHTTPRequestHandler):
    script: list = []
    requests: list = []
    cursor = 0
    lock = threading.Lock()

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8")
        try:
            body = json.loads(raw)
        except ValueError:
            body = raw
        with self.lock:
            self.requests.append({
                "method": "POST",
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "contentType": self.headers.get("Content-Type"),
                "body": body,
            })
            index = self.cursor
            type(self).cursor += 1
        step = self.script[index] if index < len(self.script) else {"status": 500, "body": {"error": {"message": "script exhausted"}}}
        wrapped = isinstance(step, dict) and ("status" in step or "body" in step)
        status = step.get("status", 200) if wrapped else 200
        value = step.get("body") if wrapped else step
        payload = value if isinstance(value, str) else json.dumps(value)
        data = payload.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _run_scenario(scenario: dict, ws: Path, port: int) -> tuple:
    script = scenario["script"]
    handler = type("H", (_Script,), {"script": script, "requests": [], "cursor": 0, "lock": threading.Lock()})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        env = {**BASE_ENV, "PYTHONPATH": str(SRC), "PYTHONDONTWRITEBYTECODE": "1",
               "SMAG_NATIVE_PROVIDER": "local",
               "SMAG_NATIVE_API_URL": "http://127.0.0.1:%d/v1/responses" % server.server_address[1],
               "SMAG_NATIVE_MODEL": "test-model", **scenario.get("env", {})}
        for key in scenario.get("dropEnv", []):
            env.pop(key, None)
        completed = subprocess.run(
            [sys.executable, "-m", "smagx.native_executor", *scenario["argv"]],
            cwd=str(ws), env=env, capture_output=True, text=True, timeout=120)
        return completed.returncode, completed.stdout, completed.stderr, list(handler.requests)
    finally:
        server.shutdown()
        server.server_close()


class NativeExecutorParityTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="native-base-"))

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def test_cli_scenarios_match_source(self):
        for scenario in DOC["scenarios"]:
            with self.subTest(scenario["id"]):
                ws = _workspace(self.base)
                code, out, err, requests = _run_scenario(scenario, ws, 0)
                actual = {
                    "exit": code,
                    "stdout": out,
                    "stderr": err,
                    "requests": requests,
                    "workspaceAfter": _tree(ws),
                }
                actual = _replace_ws(actual, ws)
                expected = {key: scenario[key] for key in ("exit", "stdout", "stderr", "requests", "workspaceAfter")}
                self.assertEqual(actual["exit"], expected["exit"], "exit")
                self.assertEqual(actual["stdout"], expected["stdout"], "stdout")
                self.assertEqual(actual["stderr"], expected["stderr"], "stderr")
                self.assertEqual(actual["requests"], expected["requests"], "requests")
                self.assertEqual(actual["workspaceAfter"], expected["workspaceAfter"], "workspace")


class ProviderNormalisationParityTests(unittest.TestCase):
    def test_usage_table(self):
        for case in DOC["normalization"]["usage"]:
            with self.subTest(repr(case["input"])[:60]):
                value = case["input"]
                if value == "__undefined__":
                    value = None
                self.assertEqual(normalize_usage(value), case["output"])

    def test_cost_table(self):
        mapping = {"__undefined__": None, "__NaN__": math.nan, "__Infinity__": math.inf}
        for case in DOC["normalization"]["cost"]:
            with self.subTest(repr(case["input"])):
                value = mapping.get(case["input"], case["input"]) if isinstance(case["input"], str) else case["input"]
                self.assertEqual(normalize_cost(value), case["output"])


if __name__ == "__main__":
    unittest.main()
