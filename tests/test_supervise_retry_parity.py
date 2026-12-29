"""Parity replay of supervise-retry.mjs superviseWithRetry (ADR-0029).

Fixture: tests/fixtures/supervise_retry_parity.json (34 scenarios). The source's supervise and replan are scripted in
both languages from the same spec; the clock is scripted, so elapsedMs is deterministic.
Compared exactly, after removing undefined-valued keys on both sides: the returned result (decision, reason, retry
projection, attempts, replans and flags), the input each attempt observed (attempt number, prior attempts, planned
instructions, runtime), and the replan calls the planner received.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.js_values import UNDEFINED  # noqa: E402
from smag_rex.supervise_retry import supervise_with_retry  # noqa: E402
from test_provenance_parity import dec  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "supervise_retry_parity.json"


FROZEN_WRITE_MARKERS = ("Cannot assign to read only property", "Cannot modify a frozen object")


def normalize_engine_message(value):
    """D-SR-4: the text of a write to a frozen object is engine-specific (V8 vs CPython). The fact is compared."""
    if isinstance(value, dict):
        return {k: normalize_engine_message(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize_engine_message(v) for v in value]
    if isinstance(value, str) and any(marker in value for marker in FROZEN_WRITE_MARKERS):
        return re.sub(r"replan failed: .*", "replan failed: <frozen-write>", value)
    return value


def strip(value):
    if isinstance(value, dict):
        return {k: strip(v) for k, v in value.items() if v is not UNDEFINED}
    if isinstance(value, (list, tuple)):
        return [strip(v) for v in value]
    return value


def _sequence(values):
    state = {"i": 0}

    def next_value(*_args):
        value = values[min(state["i"], len(values) - 1)]
        state["i"] += 1
        return value

    return next_value


class _Script:
    def __init__(self, scenario: dict):
        self.scenario = scenario
        self.seen_inputs: list = []
        self.replan_calls: list = []
        self.supervise_call = 0
        self.replan_index = 0

    async def supervise(self, input_: dict, _options: dict) -> dict:
        spec_list = self.scenario["attempts"]
        spec = spec_list[min(self.supervise_call, len(spec_list) - 1)]
        self.supervise_call += 1
        context = input_.get("retryContext", UNDEFINED)
        prior = context.get("priorAttempts", UNDEFINED) if isinstance(context, dict) else UNDEFINED
        self.seen_inputs.append({
            "attempt": context.get("attempt", UNDEFINED) if isinstance(context, dict) else UNDEFINED,
            "priorCount": len(prior) if isinstance(prior, list) else UNDEFINED,
            "plannedInstructions": input_.get("plannedInstructions", UNDEFINED),
            "planningProfile": input_.get("planningProfile", UNDEFINED),
            "runtime": input_.get("runtime", UNDEFINED),
        })
        if spec.get("throw"):
            raise RuntimeError(spec["throw"])
        return dict(spec)

    def replan(self, args: dict):
        self.replan_calls.append({
            "attempt": args["attempt"],
            "priorCount": len(args["priorAttempts"]),
            "replanNumber": args["replanNumber"],
            "plannedInstructions": args["input"].get("plannedInstructions", UNDEFINED),
            "progressState": args["progressState"],
        })
        spec = self.scenario["replan"]
        proposal = spec["proposals"][min(self.replan_index, len(spec["proposals"]) - 1)]
        self.replan_index += 1
        if proposal.get("throw"):
            raise RuntimeError(proposal["throw"])
        if proposal.get("mutate"):
            args["input"]["plannedInstructions"] = "mutated"  # frozen view: raises TypeError
            return {"changes": {"plannedInstructions": "mutated"}}
        return dec(proposal)

    def build_retry(self):
        raw = self.scenario["retry"]
        if raw == "absent":
            return None
        if not isinstance(raw, dict):
            return raw
        retry = dict(raw)
        if "clock" in retry:
            retry["clock"] = _sequence(retry["clock"])
        if isinstance(retry.get("shouldRetry"), dict):
            constant = retry["shouldRetry"]["const"]
            retry["shouldRetry"] = lambda *_a, _c=constant: _c
        if retry.get("replan") == "fn":
            retry["replan"] = self.replan
        no_progress = retry.get("noProgress")
        if isinstance(no_progress, dict) and "fingerprint" in no_progress:
            fp = no_progress["fingerprint"]
            if isinstance(fp, dict) and "values" in fp:
                nxt = _sequence(fp["values"])
                retry["noProgress"] = {**no_progress, "fingerprint": lambda _ctx, _n=nxt: _n()}
            elif isinstance(fp, dict) and fp.get("plannedFromInput"):
                def from_input(context):
                    value = context["input"].get("plannedInstructions")
                    runtime = context["input"].get("runtime")
                    env_seen = "has-env" if isinstance(runtime, dict) and "env" in runtime else "no-env"
                    planned = value if isinstance(value, str) else "none"
                    return f"{planned}|{env_seen}"
                retry["noProgress"] = {**no_progress, "fingerprint": from_input}
        return retry


class SuperviseRetryParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(FIX.read_text())

    def _run(self, row: dict):
        scenario = row["scenario"]
        script = _Script(scenario)
        retry = script.build_retry()
        options = {} if retry is None else {"retry": retry}
        input_ = dec(scenario.get("input", {}))
        result = asyncio.run(supervise_with_retry(script.supervise, input_, options))
        return result, script

    def test_every_scenario_matches_the_source(self):
        for row in self.data["rows"]:
            with self.subTest(row=row["id"]):
                result, script = self._run(row)
                expected = row["outcome"]
                self.assertIn("value", expected, "fixture rows must be values")
                self.assertEqual(strip(normalize_engine_message(result)),
                                 strip(normalize_engine_message(dec(expected["value"]))))
                self.assertEqual(strip(script.seen_inputs), strip(dec(row["seenInputs"])))
                self.assertEqual(strip(script.replan_calls), strip(dec(row["replanCalls"])))

    def test_codex_rebuild_is_applied_on_the_planned_retry(self):
        row = next(r for r in self.data["rows"] if r["id"] == "replan-runtime-rebuild-codex-applies")
        result, script = self._run(row)
        self.assertEqual(result["finalDecision"], "PASS")
        self.assertEqual(script.seen_inputs[-1]["plannedInstructions"], "rebuilt plan")
        self.assertEqual(script.seen_inputs[-1]["runtime"]["args"], ["exec", "rebuilt plan"])
        self.assertEqual(script.seen_inputs[-1]["runtime"]["env"]["KEEP"], "1")

    def test_frozen_replan_view_rejects_mutation(self):
        from smag_rex.supervise_retry import _deep_freeze_strict
        frozen = _deep_freeze_strict({"a": {"b": 1}})
        with self.assertRaises(TypeError):
            frozen["a"]["b"] = 2

    def test_fixture_covers_each_replan_branch(self):
        messages = " ".join(json.dumps(r["outcome"]) for r in self.data["rows"])
        for marker in ("replan limit reached", "authority-bearing", "did not change the current plan",
                       "replan failed", "runtime rebuild failed", "unsupported top-level fields",
                       "must be a finite positive safe integer", "budget exceeded before attempt"):
            self.assertIn(marker, messages)


if __name__ == "__main__":
    unittest.main()
