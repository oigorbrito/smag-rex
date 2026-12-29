"""Replays the SMAG MCP dispatcher and trajectory-guard scenarios recorded from smag-governance/src.

Fixtures:
- tests/fixtures/openhands_mcp_dispatch_parity.json: step outcomes, boundary calls and guard snapshots, recorded from
  openhands-mcp-contract.mjs with a deterministic stand-in boundary.
- tests/fixtures/openhands_modules_parity.json (protocolMeta.tools): the tool list recorded from the source.

The boundary here is a stand-in; file access is not part of the port.
"""

import asyncio
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.openhands_mcp_contract import SMAG_OPENHANDS_MCP_TOOLS, OpenHandsMcpDispatcher, classify_action  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
DISPATCH = FIXTURES / "openhands_mcp_dispatch_parity.json"
MODULES = FIXTURES / "openhands_modules_parity.json"


class FullBoundary:
    def __init__(self, calls):
        self.calls = calls

    async def listFiles(self, p, d):
        self.calls.append(["listFiles", p, d])
        return {"ok": True, "files": [p, d]}

    async def readFile(self, p, s=None, e=None):
        self.calls.append(["readFile", p, s, e])
        return {"ok": True, "path": p, "start": s, "end": e}

    async def search(self, pat, p):
        self.calls.append(["search", pat, p])
        return {"ok": True, "matches": []}

    async def writeFile(self, p, c):
        self.calls.append(["writeFile", p, c])
        return {"ok": False, "error": "locked"} if p == "locked.txt" else {"ok": True, "bytes": len(c)}

    async def replaceText(self, p, o, n):
        self.calls.append(["replaceText", p, o, n])
        return {"ok": True}


class PlainListingBoundary(FullBoundary):
    async def listFiles(self, p, d):
        self.calls.append(["listFiles"])
        return "plain-listing"


def _build_boundary(kind, calls):
    if kind == "full":
        return FullBoundary(calls)
    if kind == "empty":
        return object()
    if kind == "plain":
        return PlainListingBoundary(calls)
    return None


async def _run(scenario):
    inp = scenario["input"]
    calls = []
    boundary = _build_boundary(inp["boundary"], calls)
    if inp["boundary"] == "none":
        try:
            OpenHandsMcpDispatcher(boundary=None)
        except TypeError as error:
            return {"kind": "constructor-throws", "message": str(error)}, calls, None
    if inp["boundary"] == "empty":
        dispatcher = OpenHandsMcpDispatcher(boundary=boundary)
    else:
        kwargs = {"max_mutations": inp["maxMutations"]} if inp.get("maxMutations") else {}
        dispatcher = OpenHandsMcpDispatcher(boundary=boundary, **kwargs)
    steps = []
    for name, args in inp["steps"]:
        try:
            value = await dispatcher.dispatch(name, args)
            steps.append({"kind": "resolved", "value": value})
        except Exception as error:  # noqa: BLE001 - compared by message
            steps.append({"kind": "rejected", "message": str(error)})
    return {"kind": "steps", "steps": steps}, calls, dispatcher.snapshot_trajectory()


class DispatchParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.by_id = {s["id"]: s for s in json.loads(DISPATCH.read_text(encoding="utf-8"))["scenarios"]}

    def _check(self, scenario_id):
        scenario = self.by_id[scenario_id]
        outcome, calls, snapshot = asyncio.run(_run(scenario))
        self.assertEqual(outcome, scenario["outcome"], scenario_id)
        self.assertEqual(calls, scenario["calls"], f"{scenario_id}: boundary calls")
        self.assertEqual(snapshot, scenario["snapshot"], f"{scenario_id}: guard snapshot")

    def test_observe_then_read(self):
        self._check("observe-then-read")

    def test_mutation_before_observation_is_rejected_without_calling_boundary(self):
        self._check("mutation-before-observation-rejected")

    def test_submit_after_mutation_needs_post_observation(self):
        self._check("submit-after-mutation-needs-post-observation")

    def test_observe_write_observe_submit(self):
        self._check("observe-write-observe-submit")

    def test_mutation_limit(self):
        self._check("mutation-limit")

    def test_failed_mutation_is_not_counted_as_recorded(self):
        self._check("failed-mutation-is-not-counted")

    def test_unknown_tool(self):
        self._check("unknown-tool")

    def test_caller_cannot_choose_workspace(self):
        self._check("caller-cannot-choose-workspace")

    def test_unknown_argument(self):
        self._check("unknown-argument")

    def test_depth_above_maximum(self):
        self._check("depth-above-maximum")

    def test_depth_fractional(self):
        self._check("depth-fractional")

    def test_depth_integral_float_is_accepted_as_in_javascript(self):
        # The fixture cannot carry 2.0: JSON.stringify writes it as 2. Node: Number.isInteger(2.0) === true.
        self._check("depth-integral-float-accepted")
        outcome = asyncio.run(OpenHandsMcpDispatcher(boundary=FullBoundary([])).dispatch("smag_list", {"depth": 2.0}))
        self.assertEqual(outcome["files"], [".", 2.0])

    def test_depth_fractional_float_is_rejected_when_passed_as_float(self):
        with self.assertRaisesRegex(TypeError, "SMAG MCP depth must be an integer"):
            asyncio.run(OpenHandsMcpDispatcher(boundary=FullBoundary([])).dispatch("smag_list", {"depth": 1.5}))

    def test_read_end_before_start(self):
        self._check("read-end-before-start")

    def test_write_empty_path_rejected(self):
        self._check("write-empty-path-rejected")

    def test_write_empty_content_allowed(self):
        self._check("write-empty-content-allowed")

    def test_boundary_missing_method(self):
        self._check("boundary-missing-method")

    def test_dispatcher_requires_boundary(self):
        self._check("dispatcher-requires-boundary")

    def test_plain_boundary_value_is_wrapped(self):
        self._check("plain-boundary-value-wrapped")

    def test_null_arguments_rejected(self):
        self._check("null-arguments-rejected")


class ToolListParityTests(unittest.TestCase):
    def test_tool_definitions_equal_the_recorded_contract(self):
        recorded = json.loads(MODULES.read_text(encoding="utf-8"))["protocolMeta"]["tools"]
        self.assertEqual(SMAG_OPENHANDS_MCP_TOOLS, recorded)

    def test_dispatcher_exposes_the_same_tools(self):
        self.assertEqual(OpenHandsMcpDispatcher(boundary=object()).tools, SMAG_OPENHANDS_MCP_TOOLS)

    def test_classify_action_matches_source(self):
        cases = {
            "smag-list": "observation", "smag-read x": "observation", "smag-search": "observation",
            "smag-write-b64": "mutation", "smag-replace-b64 y": "mutation", "smag-submit": "terminal",
            "ls": "other", "": "other", None: "other",
        }
        for command, kind in cases.items():
            self.assertEqual(classify_action(command), kind, repr(command))


if __name__ == "__main__":
    unittest.main()
