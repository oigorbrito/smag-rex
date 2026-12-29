"""Parity replay of mission-runner.mjs and operator-supervision.mjs (ADR-0032).

Fixture: tests/fixtures/mission_runner_parity.json (36 scenarios). Scripted collaborators (supervise, deliberator,
planner, replan, capability resolver) return the same values in both languages. Compared exactly: the returned value
or error message, every call each collaborator received, the files in the missions directory and the saved file.
Timestamps are normalized to ``<ts>`` on both sides (D-MS-1).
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
from smag_rex import mission_runner as R  # noqa: E402
from test_provenance_parity import dec  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "mission_runner_parity.json"
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")
CLOCK = "2026-01-01T00:00:00Z"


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


TIMING_PREFIXES = ("elapsedMs", "durationMs", "totalDurationMs")


def drop_timing(value):
    """D-MR-6: measured wall-clock fields (elapsedMs*, durationMs*) are excluded on both sides."""
    if isinstance(value, dict):
        return {k: drop_timing(v) for k, v in value.items() if not k.startswith(TIMING_PREFIXES)}
    if isinstance(value, list):
        return [drop_timing(v) for v in value]
    return value


FROZEN_WRITE = re.compile(
    r"Cannot assign to read only property '[^']*' of object[^\"]*|Cannot modify a frozen object"
)


def normalize_engine_message(value):
    """D-SR-4: the frozen-write message is engine text (V8 vs CPython); both mean "a write was refused"."""
    if isinstance(value, str):
        return FROZEN_WRITE.sub("FROZEN_WRITE", value)
    if isinstance(value, list):
        return [normalize_engine_message(v) for v in value]
    if isinstance(value, dict):
        return {k: normalize_engine_message(v) for k, v in value.items()}
    return value


def canon(value):
    return normalize_engine_message(drop_timing(strip(norm(value))))


def build_options(scenario: dict, calls: dict) -> dict:
    options = dec(scenario.get("options") or {})
    scripts = scenario.get("scripts") or {}
    if "supervise" in scripts:
        pending = [dict(s) for s in scripts["supervise"]]

        async def supervise_fn(input_, options_=None):
            calls["supervise"].append({"input": canon(input_), "optionKeys": sorted((options_ or {}).keys())})
            if not pending:
                raise Exception("supervise script exhausted")
            step = pending.pop(0)
            if "throw" in step:
                raise Exception(step["throw"])
            return dec(step["result"])

        options["superviseFn"] = supervise_fn

    if "deliberator" in scripts:
        spec = scripts["deliberator"]

        async def deliberator(wu, _options=None):
            calls["deliberator"].append(wu["workUnitId"])
            by_id = spec.get("byId") or {}
            return dec(by_id.get(wu["workUnitId"], spec.get("default")))

        options["deliberatorFn"] = deliberator

    if "planner" in scripts or "replan" in scripts:
        replans = [dict(s) for s in scripts.get("replan", [])]
        planner = scripts.get("planner", {})

        async def planner_fn(arg, opts=None):
            if opts and "retryContext" in opts:
                calls["planner"].append({"path": "replan", "arg": canon(arg), "retryContext": canon(opts["retryContext"])})
                if not replans:
                    raise Exception("replan script exhausted")
                step = replans.pop(0)
                if "throw" in step:
                    raise Exception(step["throw"])
                if step.get("mutate"):
                    arg["task"] = "changed by planner"  # strict-mode write to the frozen planning input
                return dec(step["planned"]) if "planned" in step else {}
            calls["planner"].append({"path": "step", "arg": canon(arg)})
            if planner.get("mode") == "throw":
                raise Exception(planner["message"])
            return {**arg, "plannedInstructions": f"planned:{arg['workUnitId']}", "planningProfile": "p1"}

        options["plannerFn"] = planner_fn

    if "capability" in scripts:
        spec = scripts["capability"]

        async def capability(wu, _options=None):
            calls["capability"].append(wu["workUnitId"])
            if "throw" in spec:
                raise Exception(spec["throw"])
            return dec(spec["value"])

        options["capabilityResolverFn"] = capability
    return options


async def _run(scenario: dict, directory: str, calls: dict):
    options = build_options(scenario, calls)
    if scenario["target"] == "id":
        target = scenario["mission"]["missionId"]
    else:
        target = dec(scenario["mission"])
    try:
        if scenario["kind"] == "step":
            value = await R.run_mission_step(target, directory, options, clock=lambda: CLOCK)
        else:
            value = await R.run_mission_until_stop(target, directory, options, clock=lambda: CLOCK)
        return {"value": canon(value)}
    except Exception as error:  # noqa: BLE001 - parity compares the message
        return {"threw": str(error) or type(error).__name__}


class MissionRunnerParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(FIX.read_text())
        cls.tmp = tempfile.mkdtemp(prefix="smag-rex-runner-")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_every_scenario_matches_the_source(self):
        for row in self.data["rows"]:
            with self.subTest(row=row["id"]):
                scenario = row["scenario"]
                directory = Path(self.tmp) / row["id"]
                (directory / ".smag" / "missions").mkdir(parents=True)
                if scenario.get("config") is not None:
                    (directory / ".smag" / "config.json").write_text(json.dumps(scenario["config"], indent=2) + "\n")
                if scenario["target"] == "id":
                    (directory / ".smag" / "missions" / f"{scenario['mission']['missionId']}.json").write_text(
                        json.dumps(scenario["mission"], indent=2) + "\n")

                calls = {"supervise": [], "planner": [], "deliberator": [], "capability": []}
                got = asyncio.run(_run(scenario, str(directory), calls))

                if "threw" in row["outcome"]:
                    self.assertEqual(got.get("threw"), row["outcome"]["threw"])
                else:
                    self.assertNotIn("threw", got, f"unexpected error: {got.get('threw')}")
                    self.assertEqual(got["value"], canon(dec(row["outcome"]["value"])))

                self.assertEqual(calls["supervise"], [{"input": canon(dec(c["input"])), "optionKeys": c["optionKeys"]}
                                                      for c in row["calls"]["supervise"]])
                self.assertEqual(calls["planner"], [canon(dec(c)) for c in row["calls"]["planner"]])
                self.assertEqual(calls["deliberator"], row["calls"]["deliberator"])
                self.assertEqual(calls["capability"], row["calls"]["capability"])

                missions = directory / ".smag" / "missions"
                files = sorted(p.name for p in missions.iterdir())
                self.assertEqual(files, row["files"])
                if row["fileContent"] is not None:
                    saved = canon(json.loads((missions / files[0]).read_text(encoding="utf-8")))
                    self.assertEqual(saved, canon(dec(row["fileContent"])))

    def test_source_post_save_mutation_defect_is_reproduced(self):
        # D-MR-1: the source assigns wu.result / wu.warnings after saving; the next save rejects those keys.
        rows = {r["id"]: r for r in self.data["rows"]}
        self.assertEqual(rows["until-skip-then-next-throws"]["outcome"]["threw"],
                         "Unknown schema key in Work Unit: result")
        self.assertEqual(rows["until-warn-then-next-throws"]["outcome"]["threw"],
                         "Unknown schema key in Work Unit: warnings")


if __name__ == "__main__":
    unittest.main()
