"""Replays the mini-SWE command broker scenarios recorded from smag-governance/src/mini-swe-command-broker.mjs.

Broker scenarios run against the ported capability boundary on a fresh workspace with the same files as the recording.
The workspace tree after each call is compared too, so a denied command that still wrote a file would fail. Recorded
paths are stored as <WS>. The boundary environment is fixed to PATH on both sides (see the generator).
"""

import asyncio
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.capability_boundary import create_smag_capability_boundary  # noqa: E402
from smag_rex.mini_swe_command_broker import (  # noqa: E402
    create_isolated_mini_swe_command_broker,
    create_mini_swe_command_broker,
    parse_command_line,
)

FIXTURE = ROOT / "tests" / "fixtures" / "mini_swe_command_broker_parity.json"
DOC = json.loads(FIXTURE.read_text(encoding="utf-8"))
ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin"}
ALLOWED = ["cat", "echo", "sleep"]
GOOD = {"evidenceClass": "EXECUTED", "capabilities": {"filesystem": True, "network": True, "credentials": True}}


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


def _workspace(base: Path) -> Path:
    ws = Path(tempfile.mkdtemp(prefix="broker-", dir=base))
    (ws / "sub").mkdir()
    (ws / "a.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    (ws / "sub" / "b.txt").write_text("bravo\n", encoding="utf-8")
    return ws


def _json(value):
    return json.loads(json.dumps(value))


def _settle_coro(coro):
    async def run():
        try:
            return {"kind": "resolved", "value": _json(await coro)}
        except Exception as error:  # noqa: BLE001
            return {"kind": "rejected", "message": str(error)}
    return run()


def _expected(value, ws: Path):
    """Substitute the <WS> placeholder with this run's workspace path."""
    return json.loads(json.dumps(value).replace("<WS>", str(ws)))


class ParseCommandLineParityTests(unittest.TestCase):
    def test_parse_cases(self):
        for row in DOC["scenarios"]:
            if not row["id"].startswith("parse:"):
                continue
            with self.subTest(row["id"]):
                text = json.loads(row["id"][len("parse:"):])
                try:
                    outcome = {"kind": "resolved", "value": parse_command_line(text)}
                except ValueError as error:
                    outcome = {"kind": "rejected", "message": str(error)}
                self.assertEqual(outcome, row["outcome"])


class CommandBrokerParityTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="broker-base-"))

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def test_broker_scenarios(self):
        for row in DOC["scenarios"]:
            if "request" not in row:
                continue
            with self.subTest(row["id"]):
                ws = _workspace(self.base)
                boundary = create_smag_capability_boundary(str(ws), network="deny", environment=ENV)
                options = {"boundary": boundary, "allowed_commands": ALLOWED}
                if row["id"] == "timeout-clamped-to-max":
                    options["max_timeout_ms"] = 200
                broker = create_mini_swe_command_broker(**options)
                request = row["request"]
                outcome = asyncio.run(_settle_coro(broker(request)))
                self.assertEqual(outcome, _expected(row["outcome"], ws))
                self.assertEqual(_tree(ws), _expected(row["workspaceAfter"], ws))


class IsolatedBrokerParityTests(unittest.TestCase):
    def test_isolated_scenarios(self):
        cases = {
            "isolated-runner-missing": dict(runner=None, attestation=GOOD, request={"command": "x"}),
            "isolated-attestation-missing": dict(runner="fake", attestation=None, request={"command": "x"}),
            "isolated-evidence-asserted": dict(runner="fake", attestation={**GOOD, "evidenceClass": "ASSERTED"}, request={"command": "x"}),
            "isolated-network-missing": dict(runner="fake", attestation={**GOOD, "capabilities": {"filesystem": True, "network": False, "credentials": True}}, request={"command": "x"}),
            "isolated-credentials-string": dict(runner="fake", attestation={**GOOD, "capabilities": {"filesystem": True, "network": True, "credentials": "yes"}}, request={"command": "x"}),
            "isolated-run": dict(runner="fake", attestation=GOOD, request={"command": "pytest -q", "workspaceRoot": "/w", "timeoutMs": 99999}),
            "isolated-cwd-refused": dict(runner="fake", attestation=GOOD, request={"command": "pytest", "cwd": "sub"}),
            "isolated-blank-command": dict(runner="fake", attestation=GOOD, request={"command": ""}),
        }
        row_by_id = {row["id"]: row for row in DOC["scenarios"] if row["id"].startswith("isolated-")}
        self.assertEqual(set(cases), set(row_by_id))
        for scenario_id, case in cases.items():
            with self.subTest(scenario_id):
                calls: list = []

                def runner(call):
                    calls.append(call)
                    return {"ok": True, "echoed": call["command"]}

                try:
                    broker = create_isolated_mini_swe_command_broker(
                        runner=runner if case["runner"] == "fake" else None,
                        attestation=case["attestation"],
                    )
                    outcome = asyncio.run(_settle_coro(broker(case["request"])))
                except Exception as error:  # noqa: BLE001 - construction-time refusals
                    outcome = {"kind": "rejected", "message": str(error)}
                expected = row_by_id[scenario_id]
                self.assertEqual(outcome, expected["outcome"])
                if "runnerCalls" in expected:
                    normalized = [{k: v for k, v in call.items() if v is not None} for call in calls]
                    self.assertEqual(normalized, expected["runnerCalls"])


if __name__ == "__main__":
    unittest.main()
