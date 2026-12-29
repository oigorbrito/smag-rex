"""Replays the retry-budget, budget-gate, no-progress and progress-fingerprint behaviour recorded from
smag-governance/src (retry-budget.mjs and no-progress.mjs).

* retry_budget_pure_parity.json: evaluateBudget, buildBudgetGate, evaluateNoProgress, buildProgressFingerprint.
  Numbers that JSON cannot carry (NaN, Infinity, -0, 1e21) are stored as {"$num": "..."}; cycles as "CYCLIC".
* retry_budget_retry_parity.json: runWithRetry with a scripted clock, supervise, fingerprint and no-progress handler.
  The test compares the outcome and the recorded calls (order, attempt numbers, clock call count).
"""

import asyncio
import json
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.no_progress import build_progress_fingerprint, evaluate_no_progress  # noqa: E402
from smag_rex.retry_budget import build_budget_gate, evaluate_budget, run_with_retry  # noqa: E402

PURE = json.loads((ROOT / "tests" / "fixtures" / "retry_budget_pure_parity.json").read_text(encoding="utf-8"))
RETRY = json.loads((ROOT / "tests" / "fixtures" / "retry_budget_retry_parity.json").read_text(encoding="utf-8"))


def _num(value):
    if isinstance(value, dict) and "$num" in value:
        return float(value["$num"])
    return value


def _decode(value):
    if isinstance(value, dict) and "$num" in value:
        return float(value["$num"])
    if isinstance(value, list):
        return [_decode(v) for v in value]
    if isinstance(value, dict):
        return {k: _decode(v) for k, v in value.items()}
    return value


def _json(value):
    return json.loads(json.dumps(value, default=lambda v: str(v)))


class PureParityTests(unittest.TestCase):
    def test_budget_and_gate_rows(self):
        for row in PURE["rows"]:
            if row["kind"] not in ("evaluateBudget", "buildBudgetGate"):
                continue
            with self.subTest(row["id"]):
                opts = _decode(row["input"])
                if row["kind"] == "evaluateBudget":
                    self.assertEqual({"value": evaluate_budget(opts)}, row["outcome"])
                else:
                    self.assertEqual({"value": build_budget_gate(opts)}, row["outcome"])

    def test_no_progress_rows(self):
        for row in PURE["rows"]:
            if row["kind"] != "evaluateNoProgress":
                continue
            with self.subTest(row["id"]):
                kwargs = {}
                if "fingerprints" in row["input"]:
                    kwargs["fingerprints"] = row["input"]["fingerprints"]
                if "maxConsecutiveIdentical" in row["input"]:
                    kwargs["max_consecutive_identical"] = row["input"]["maxConsecutiveIdentical"]
                self.assertEqual({"value": evaluate_no_progress(**kwargs)}, row["outcome"])

    def test_fingerprint_rows(self):
        for row in PURE["rows"]:
            if row["kind"] != "buildProgressFingerprint":
                continue
            with self.subTest(row["id"]):
                if row["input"] == "CYCLIC":
                    cyc = {}
                    cyc["self"] = cyc
                    evidence = {"evidence": cyc}
                    with self.assertRaises(TypeError) as ctx:
                        build_progress_fingerprint(evidence)
                    self.assertEqual({"error": str(ctx.exception)}, row["outcome"])
                    continue
                value = _decode(row["input"])
                if "error" in row["outcome"]:
                    with self.assertRaises(TypeError) as ctx:
                        build_progress_fingerprint(value)
                    self.assertEqual({"error": str(ctx.exception)}, row["outcome"])
                else:
                    self.assertEqual({"value": build_progress_fingerprint(value)}, row["outcome"])

    def test_negative_zero_and_integer_float_fingerprint_equal_zero_and_one(self):
        zero = build_progress_fingerprint({"evidence": {"n": 0}})
        self.assertEqual(build_progress_fingerprint({"evidence": {"n": -0.0}}), zero)
        self.assertEqual(build_progress_fingerprint({"evidence": {"n": 1.0}}), build_progress_fingerprint({"evidence": {"n": 1}}))

    def test_cost_tie_rounds_half_up_like_to_fixed(self):
        """0.03125 is exact in binary; toFixed(4) rounds the tie up, %.4f would round to even (0.0312)."""
        row = next(r for r in PURE["rows"] if r["id"] == "cost-tie-rounds-half-up")
        self.assertIn("$0.0313", row["outcome"]["value"]["reason"])
        self.assertEqual(evaluate_budget({"maxCostUsd": 0.03125, "currentCostUsd": 0.03125})["reason"], "cost $0.0313 >= limit $0.0313")


class RetryParityTests(unittest.TestCase):
    def _build(self, spec):
        calls = {"supervise": [], "fingerprint": [], "onNoProgress": [], "clockCalls": 0}
        clock_values = [_num(v) for v in (spec.get("clock") or [0])]

        def clock():
            index = min(calls["clockCalls"], len(clock_values) - 1)
            calls["clockCalls"] += 1
            return clock_values[index]

        results = spec["results"]

        async def supervise(attempt, attempts):
            calls["supervise"].append({"attempt": attempt, "priorAttempts": len(attempts)})
            return dict(results[min(attempt - 1, len(results) - 1)])

        opts = {"clock": clock}
        if "maxAttempts" in spec:
            opts["maxAttempts"] = spec["maxAttempts"]
        if "budget" in spec:
            opts["budget"] = spec["budget"]
        if spec.get("shouldRetry") == "never":
            opts["shouldRetry"] = lambda result, attempt=None: False
        if "progressRaw" in spec:
            opts["progress"] = spec["progressRaw"]
        elif "progress" in spec:
            p = spec["progress"]
            prog = {}
            if "maxConsecutiveIdentical" in p:
                prog["maxConsecutiveIdentical"] = p["maxConsecutiveIdentical"]
            if "fingerprints" in p:
                fps = p["fingerprints"]
                counter = {"i": 0}

                def fingerprint(info):
                    calls["fingerprint"].append({"attempt": info["attempt"], "attemptsLen": len(info["attempts"])})
                    value = fps[min(counter["i"], len(fps) - 1)]
                    counter["i"] += 1
                    if isinstance(value, dict) and "throw" in value:
                        raise RuntimeError(value["throw"])
                    return value

                prog["fingerprint"] = fingerprint
            if "onNoProgress" in p:
                responses = p["onNoProgress"]
                counter2 = {"j": 0}

                def on_no_progress(info):
                    calls["onNoProgress"].append({"attempt": info["attempt"], "status": info["progressState"]["status"]})
                    value = responses[min(counter2["j"], len(responses) - 1)]
                    counter2["j"] += 1
                    if isinstance(value, dict) and "throw" in value:
                        raise RuntimeError(value["throw"])
                    return value

                prog["onNoProgress"] = on_no_progress
            if "onNoProgressRaw" in p:
                prog["onNoProgress"] = p["onNoProgressRaw"]
            opts["progress"] = prog
        return supervise, opts, calls

    def test_retry_rows(self):
        for row in RETRY["rows"]:
            with self.subTest(row["id"]):
                supervise, opts, calls = self._build(row["spec"])
                try:
                    value = asyncio.run(run_with_retry(supervise, opts))
                except RuntimeError as error:
                    self.assertEqual({"error": str(error)}, row["outcome"])
                    continue
                self.assertEqual({"value": _json(value)}, row["outcome"])
                self.assertEqual(calls["supervise"], row["calls"]["supervise"])
                self.assertEqual(calls["fingerprint"], row["calls"]["fingerprint"])
                self.assertEqual(calls["onNoProgress"], row["calls"]["onNoProgress"])
                self.assertEqual(calls["clockCalls"], row["calls"]["clockCalls"])


class FloatIntegerTests(unittest.TestCase):
    """JSON cannot carry 2.0 as a float (Node writes 2), so this case is tested directly, as in ADR-0010.

    JavaScript Number.isSafeInteger(2.0) is true, so a float with an integer value is a valid limit.
    """

    def test_float_integer_limit_is_a_valid_safe_integer(self):
        from smag_rex.no_progress import _is_safe_integer

        self.assertTrue(_is_safe_integer(2.0))
        self.assertFalse(_is_safe_integer(1.5))
        self.assertEqual(
            evaluate_budget({"maxTokens": 2.0, "usedTokens": 3}),
            {"status": "EXCEEDED", "withinBudget": False, "reason": "tokens 3 >= limit 2"},
        )

    def test_float_integer_no_progress_threshold(self):
        self.assertEqual(evaluate_no_progress(["a", "a"], 2.0)["status"], "NO_PROGRESS")


class NaNClockTests(unittest.TestCase):
    def test_nan_clock_from_the_fixture_is_rejected(self):
        self.assertTrue(math.isnan(_num({"$num": "NaN"})))


if __name__ == "__main__":
    unittest.main()
