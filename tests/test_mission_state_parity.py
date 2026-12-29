"""Parity replay of mission-state.mjs (ADR-0031).

Fixture: tests/fixtures/mission_state_parity.json (66 scenarios: 49 validation or creation cases, 17 transition
sequences with an on-disk mission). Timestamps are normalized to ``<ts>`` on both sides (D-MS-1). Compared exactly:
the validation outcome or message, every operation's value and error message, the in-memory mission after each
operation, the files left in the missions directory, and the saved file's content.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.js_values import UNDEFINED  # noqa: E402
from smag_rex import mission_state as M  # noqa: E402
from test_provenance_parity import dec  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "mission_state_parity.json"
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


def norm(value):
    if isinstance(value, str) and ISO.match(value):
        return "<ts>"
    if isinstance(value, list):
        return [norm(v) for v in value]
    if isinstance(value, dict):
        return {k: norm(v) for k, v in value.items()}
    return value


def strip(value):
    if isinstance(value, dict):
        return {k: strip(v) for k, v in value.items() if v is not UNDEFINED}
    if isinstance(value, list):
        return [strip(v) for v in value]
    return value


async def _run_ops(row: dict, directory: str):
    mission = dec(row["scenario"]["mission"]) if "mission" in row["scenario"] else None
    out = []
    for op in row["scenario"]["ops"]:
        kind = op["op"]
        try:
            if kind == "status":
                M.update_mission_status(mission)
                value = None
            elif kind == "next":
                wu = M.get_next_eligible_work_unit(mission)
                value = wu["workUnitId"] if wu else None
            elif kind == "select":
                wu = await M.select_and_start_next_work_unit(mission, directory, op.get("executor", "default-executor"))
                value = wu["workUnitId"] if wu else None
            elif kind == "record":
                value = await M.record_work_unit_result(mission, op["id"], dec(op["result"]), directory)
            elif kind == "reconcile":
                value = await M.reconcile_work_unit(mission, op["id"], op["action"], directory)
            elif kind == "load":
                mission = await M.load_mission(op["id"], directory)
                value = None
            elif kind == "save":
                await M.save_mission(mission, directory)
                value = None
            else:
                raise AssertionError(kind)
            out.append({"op": kind, "ok": True, "value": norm(strip(value)) if value is not None else None,
                        "mission": norm(strip(mission))})
        except M.MissionError as error:
            out.append({"op": kind, "threw": str(error), "mission": norm(strip(mission))})
    return out


class MissionStateParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(FIX.read_text())
        cls.tmp = tempfile.mkdtemp(prefix="smag-rex-mission-")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_validation_and_creation_rows_match_the_source(self):
        for row in self.data["rows"]:
            if "outcome" not in row:
                continue
            with self.subTest(row=row["id"]):
                scenario = row["scenario"]
                try:
                    if "validate" in scenario:
                        M.validate_mission(dec(scenario["validate"]))
                        got = {"value": "valid"}
                    else:
                        created = M.create_mission(scenario["create"]["missionId"], scenario["create"]["source"],
                                                   scenario["create"].get("workUnits", []),
                                                   scenario["create"].get("options", {}),
                                                   clock=lambda: "2026-01-01T00:00:00Z")
                        got = {"value": norm(strip(created))}
                except M.MissionError as error:
                    got = {"threw": str(error)}
                expected = row["outcome"]
                if "value" in expected and isinstance(expected["value"], dict):
                    self.assertEqual(norm(strip(got.get("value", {}))), norm(strip(dec(expected["value"]))))
                elif "value" in expected:
                    self.assertEqual(got.get("value"), expected["value"])
                else:
                    self.assertEqual(got.get("threw"), expected["threw"])

    def test_transition_rows_match_the_source(self):
        for row in self.data["rows"]:
            if "ops" not in row:
                continue
            with self.subTest(row=row["id"]):
                directory = Path(self.tmp) / row["id"]
                shutil.rmtree(directory, ignore_errors=True)
                (directory).mkdir(parents=True)
                seed = row["scenario"].get("seedFile")
                if seed is not None:
                    missions = directory / ".smag" / "missions"
                    missions.mkdir(parents=True)
                    (missions / f"{seed['missionId']}.json").write_text(
                        json.dumps(seed, indent=2) + "\n", encoding="utf-8")
                got = asyncio.run(_run_ops(row, str(directory)))
                self.assertEqual(len(got), len(row["ops"]))
                for have, want in zip(got, row["ops"]):
                    self.assertEqual(strip(have), strip(dec(want)))
                missions = directory / ".smag" / "missions"
                files = sorted(p.name for p in missions.iterdir()) if missions.exists() else []
                self.assertEqual(files, row["files"], "no temporary save file may be left behind")
                if row.get("fileContent") is not None:
                    content = norm(json.loads((missions / files[0]).read_text(encoding="utf-8")))
                    self.assertEqual(strip(content), strip(dec(row["fileContent"])))

    def test_unsafe_mission_ids_are_refused_before_any_io(self):
        with self.assertRaises(M.MissionError) as ctx:
            asyncio.run(M.load_mission("a/b", self.tmp))
        self.assertEqual(str(ctx.exception), "Invalid missionId")

    def test_running_unit_becomes_reconciliation_on_load(self):
        row = next(r for r in self.data["rows"] if r["id"] == "tx-reconcile-retry")
        self.assertEqual(row["ops"][1]["mission"]["status"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
