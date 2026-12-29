"""Replays the OpenHands runtime spec and probe scenarios recorded from smag-governance/src.

Probe scenarios run real child processes: small stub executables in tests/fixtures/openhands_runtime/ print the JSON
the probe expects (or fail on purpose). This checks the probe logic and its handling of spawn errors, not OpenHands.
Recorded absolute paths are stored as <FIXTURE_DIR> and replaced here.
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex import openhands_runtime_probe as probe  # noqa: E402
from smag_rex import openhands_runtime_spec as spec  # noqa: E402

FIXTURE_DIR = ROOT / "tests" / "fixtures" / "openhands_runtime"
FIXTURE = ROOT / "tests" / "fixtures" / "openhands_runtime_probe_parity.json"


def _load():
    text = FIXTURE.read_text(encoding="utf-8").replace("<FIXTURE_DIR>", str(FIXTURE_DIR))
    return {entry["id"]: entry for entry in json.loads(text)["scenarios"]}


SCENARIOS = _load()


def _command(name):
    return str(FIXTURE_DIR / name)


class SpecTests(unittest.TestCase):
    def test_minimum_python_matches_source(self):
        for scenario_id, entry in SCENARIOS.items():
            if entry["kind"] != "minimum":
                continue
            with self.subTest(scenario_id):
                self.assertEqual(spec.python_meets_openhands_minimum(entry["input"]), entry["outcome"])

    def test_resolution_matches_source(self):
        managed = Path("/managed/python")
        exists = lambda p: Path(p) == managed  # noqa: E731
        cases = [
            ("resolve-env-override", "linux", {"SMAG_OPENHANDS_PYTHON": "/custom/py"}, managed),
            ("resolve-managed-exists", "linux", {}, managed),
            ("resolve-fallback-linux", "linux", {}, Path("/missing/python")),
            ("resolve-fallback-win32", "win32", {}, Path("/missing/python")),
        ]
        for scenario_id, platform, env, managed_path in cases:
            with self.subTest(scenario_id):
                value = spec.resolve_openhands_python(platform=platform, env=env, managed_python=managed_path, exists=exists)
                self.assertEqual(value, SCENARIOS[scenario_id]["outcome"])

    def test_managed_paths_match_source_relative_to_repo_root(self):
        # The source lives in smag, the port in smag-rex; each managed venv is under its own repository root.
        source_root = "/home/user/smag/"
        for platform, scenario_id in [("linux", "managed-python-linux"), ("win32", "managed-python-win32")]:
            with self.subTest(platform):
                source_relative = SCENARIOS[scenario_id]["outcome"].removeprefix(source_root)
                port_relative = Path(spec.openhands_managed_python(platform)).relative_to(spec.OPENHANDS_REPO_ROOT)
                self.assertEqual(port_relative.as_posix(), source_relative)


class ProbeTests(unittest.TestCase):
    def _assert_probe(self, scenario_id, fn):
        entry = SCENARIOS[scenario_id]
        command = _command(entry["input"]) if not entry["input"].startswith("no-such") else str(FIXTURE_DIR / "no-such-python")
        self.assertEqual(fn(command), entry["outcome"], scenario_id)

    def test_packages(self):
        self._assert_probe("packages-match", probe.probe_openhands_packages)
        self._assert_probe("packages-mismatch", probe.probe_openhands_packages)
        self._assert_probe("packages-badjson", probe.probe_openhands_packages)
        self._assert_probe("packages-exit3", probe.probe_openhands_packages)
        self._assert_probe("packages-missing-command", probe.probe_openhands_packages)

    def test_imports(self):
        self._assert_probe("imports-ok", probe.probe_openhands_runtime_imports)
        self._assert_probe("imports-fail", probe.probe_openhands_runtime_imports)
        self._assert_probe("imports-badjson", probe.probe_openhands_runtime_imports)
        self._assert_probe("imports-exit3", probe.probe_openhands_runtime_imports)
        self._assert_probe("imports-missing-command", probe.probe_openhands_runtime_imports)

    def test_assert_ready(self):
        ok = SCENARIOS["assert-ready-ok"]["outcome"]["value"]
        result = probe.assert_openhands_runtime_ready(_command("stub-match.sh"))
        self.assertEqual(result["packages"], ok["packages"])
        self.assertEqual(result["imports"], ok["imports"])
        for scenario_id, name in [("assert-ready-packages-fail", "stub-mismatch.sh"), ("assert-ready-imports-fail", "stub-import-fail.sh")]:
            with self.subTest(scenario_id):
                with self.assertRaises(RuntimeError) as ctx:
                    probe.assert_openhands_runtime_ready(_command(name))
                self.assertEqual(str(ctx.exception), SCENARIOS[scenario_id]["outcome"]["message"])

    def test_manifest_cases(self):
        for scenario_id, entry in SCENARIOS.items():
            if entry["kind"] != "manifest":
                continue
            with self.subTest(scenario_id):
                installed = entry["input"]["installed"]
                result = probe.inspect_openhands_runtime_manifest(
                    manifest_path=FIXTURE_DIR / entry["input"]["file"], installed=installed)
                self.assertEqual(result, entry["outcome"])


if __name__ == "__main__":
    unittest.main()
