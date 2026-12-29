"""SweAgentHost defaults follow the donor's createSweAgentProcessBridge (ADR-0039).

Each default is observed through behaviour: the command the host would run, the configuration the host writes for the
entry point, or the path it reads. The three environment variables are removed for each test and restored afterwards.
"""

import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex import swe_agent_runtime_spec as spec  # noqa: E402
from smag_rex.swe_agent_host import SweAgentHost, default_spawn_sync  # noqa: E402

SOURCE_STUB = ROOT / "tests" / "fixtures" / "swe_agent_source_stub"
SNAPSHOT = {"files": [{"path": "a.txt", "content": "hello\n"}]}
ENV_KEYS = ("SMAG_SWE_AGENT_PYTHON", "SMAG_SWE_AGENT_MODEL", "SMAG_SWE_AGENT_OLLAMA_URL")


class _Env:
    """Sets the given variables and removes the others from the three that matter, then restores the process."""

    def __init__(self, **values):
        self.values = values

    def __enter__(self):
        self.saved = {k: os.environ.pop(k) for k in ENV_KEYS if k in os.environ}
        os.environ.update(self.values)
        return self

    def __exit__(self, *exc):
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        os.environ.update(self.saved)
        return False


def _recording_run(calls, config_sink=None):
    """Stands in for the entry point: records the command and, if asked, the configuration written for it."""

    def run(command, args, **kwargs):
        calls.append(command)
        if config_sink is not None:
            match = re.search(r'Path\((".*?")\)', args[1])
            config_sink.append(json.loads(Path(json.loads(match.group(1))).read_text(encoding="utf-8")))
        return {"stopped": False, "code": None, "status": 0, "stdout": "", "stderr": ""}

    return run


class SweAgentHostDefaultsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="swe-defaults-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _execute(self, host):
        return host.execute(task="fix a.txt", workspace_snapshot=SNAPSHOT, signal=None)

    def test_python_comes_from_the_environment_override(self):
        calls = []
        with _Env(SMAG_SWE_AGENT_PYTHON="/opt/py/bin/python3.11"):
            host = SweAgentHost(model="qwen2.5:7b", source_root=str(SOURCE_STUB), run=_recording_run(calls),
                                spawn=default_spawn_sync)
            self._execute(host)
        self.assertEqual(calls, ["/opt/py/bin/python3.11"])

    def test_python_falls_back_to_the_system_interpreter(self):
        if os.path.exists(str(spec.swe_agent_managed_python())):
            self.skipTest("a managed SWE-agent venv exists in this checkout")
        calls = []
        with _Env():
            host = SweAgentHost(model="qwen2.5:7b", source_root=str(SOURCE_STUB), run=_recording_run(calls),
                                spawn=default_spawn_sync)
            self._execute(host)
        self.assertEqual(calls, ["python3"])

    def test_model_falls_back_to_the_environment(self):
        configs = []
        with _Env(SMAG_SWE_AGENT_MODEL="qwen2.5:7b"):
            host = SweAgentHost(source_root=str(SOURCE_STUB), run=_recording_run([], configs), spawn=default_spawn_sync)
            self._execute(host)
        self.assertEqual(configs[0]["agent"]["model"]["name"], "ollama/qwen2.5:7b")

    def test_api_base_comes_from_the_environment(self):
        configs = []
        with _Env(SMAG_SWE_AGENT_OLLAMA_URL="http://ollama.internal:11434"):
            host = SweAgentHost(model="qwen2.5:7b", source_root=str(SOURCE_STUB), run=_recording_run([], configs),
                                spawn=default_spawn_sync)
            self._execute(host)
        self.assertEqual(configs[0]["agent"]["model"]["api_base"], "http://ollama.internal:11434")

    def test_api_base_defaults_to_localhost_when_unset(self):
        configs = []
        with _Env():
            host = SweAgentHost(model="qwen2.5:7b", source_root=str(SOURCE_STUB), run=_recording_run([], configs),
                                spawn=default_spawn_sync)
            self._execute(host)
        self.assertEqual(configs[0]["agent"]["model"]["api_base"], "http://127.0.0.1:11434")

    def test_explicit_arguments_win_over_the_environment(self):
        configs = []
        calls = []
        with _Env(SMAG_SWE_AGENT_PYTHON="/opt/py", SMAG_SWE_AGENT_MODEL="other", SMAG_SWE_AGENT_OLLAMA_URL="http://env:1"):
            host = SweAgentHost(model="qwen2.5:7b", python="/explicit/python", api_base="http://arg:2",
                                source_root=str(SOURCE_STUB), run=_recording_run(calls, configs), spawn=default_spawn_sync)
            self._execute(host)
        self.assertEqual(calls, ["/explicit/python"])
        self.assertEqual(configs[0]["agent"]["model"]["api_base"], "http://arg:2")
        self.assertEqual(configs[0]["agent"]["model"]["name"], "ollama/qwen2.5:7b")

    def test_source_root_defaults_to_the_managed_runtime(self):
        # The managed source is not installed in this checkout, so execution must read from the managed location and fail
        # there, as the donor does. The failure names the managed path.
        with _Env():
            host = SweAgentHost(model="qwen2.5:7b", run=_recording_run([]), spawn=default_spawn_sync)
            with self.assertRaises(FileNotFoundError) as ctx:
                self._execute(host)
        self.assertIn(str(spec.SWE_AGENT_SOURCE_ROOT), str(ctx.exception))

    def test_model_is_still_required(self):
        with _Env():
            with self.assertRaises(TypeError) as ctx:
                SweAgentHost(source_root=str(SOURCE_STUB))
        self.assertEqual(str(ctx.exception), "SWE-agent process bridge requires model")


if __name__ == "__main__":
    unittest.main()
