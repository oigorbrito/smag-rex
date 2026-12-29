"""Parity replay of supervisor-session.mjs (ADR-0030).

Fixture: tests/fixtures/supervisor_session_parity.json (26 scenarios). The supervise function, executor adapter,
readiness probe and observers are scripted from the same spec in both languages.
Compared exactly, after removing undefined-valued keys and every ``at`` timestamp (D-SS-1): each action's outcome and
state, the final state, the lifecycle snapshot, the observer calls, adapter calls, supervise calls, and the upstream
callback calls. Error names and messages are compared as recorded by the source.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.js_values import UNDEFINED  # noqa: E402
from smag_rex.supervisor_session import SupervisorSessionBuildError, create_supervisor_session  # noqa: E402
from test_provenance_parity import dec  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "supervisor_session_parity.json"


def strip(value):
    if isinstance(value, dict):
        return {k: strip(v) for k, v in value.items() if v is not UNDEFINED and k != "at"}
    if isinstance(value, (list, tuple)):
        return [strip(v) for v in value]
    return value


async def _maybe_await(value):
    return await value if inspect.isawaitable(value) else value


class _Scenario:
    def __init__(self, row: dict):
        self.scenario = row["scenario"]
        self.adapter_calls: list = []
        self.supervise_calls: list = []
        self.upstream_calls: list = []
        self.on_event_calls: list = []

    def adapter(self):
        spec = self.scenario.get("adapter")
        if spec is None:
            return None
        harness = self

        class Adapter:
            def _method(self_, name, value):
                async def fn(payload):
                    harness.adapter_calls.append(name)
                    if value == "ok":
                        return None
                    if isinstance(value, dict) and value.get("throw"):
                        raise RuntimeError(value["throw"])
                    return value
                return fn

        adapter = Adapter()
        readiness_spec = spec.get("readiness", {"status": "READY"})

        async def readiness(payload):
            harness.adapter_calls.append("readiness")
            if isinstance(readiness_spec, dict) and readiness_spec.get("throw"):
                raise RuntimeError(readiness_spec["throw"])
            return readiness_spec

        return {
            "prepare": adapter._method("prepare", spec.get("prepare", "ok")),
            "build": adapter._method("build", spec.get("build", "ok")),
            "readiness": readiness,
        }

    async def supervise(self, input_: dict, options: dict):
        spec = self.scenario.get("supervise") or {}
        self.supervise_calls.append({
            "targetWorkspace": input_.get("targetWorkspace", UNDEFINED),
            "optionKeys": sorted(options.keys()),
            "hasAdapter": options.get("executorAdapter") is not None,
        })
        for event in spec.get("startEvents", []):
            await _maybe_await(options["onExecutorStart"]({"command": event["command"]}))
        for event in spec.get("processEvents", []):
            options["onProcessEvent"](event)
        if spec.get("throw"):
            raise RuntimeError(spec["throw"])
        return dict(spec.get("result", {"finalDecision": "PASS", "reason": "scripted",
                                        "runtime": {"status": "PASS"}}))

    def options(self) -> dict:
        harness = self
        options: dict = {"supervise": self.supervise, "executorAdapter": None}
        adapter = self.adapter()
        if adapter is not None:
            options["executorAdapter"] = adapter
        scenario = self.scenario

        def on_event(event):
            harness.on_event_calls.append(dict(event))
            if scenario.get("onEventThrows"):
                raise RuntimeError("observer failed")

        options["onEvent"] = on_event
        if scenario.get("readinessProbe"):
            probe = scenario["readinessProbe"]

            async def readiness_probe(payload):
                if probe.get("throw"):
                    raise RuntimeError(probe["throw"])
                return probe.get("value")

            options["readinessProbe"] = readiness_probe
        return options


def _run_action(session, action: str, harness: _Scenario):
    scenario = harness.scenario
    if action == "build":
        result = asyncio.run(session.build())
        return {"action": action, "ok": True, "value": "session" if result is session else "other",
                "state": session.state}
    if action in ("run", "runUpstream"):
        run_options: dict = {}
        if action == "runUpstream":
            upstream = scenario.get("runUpstream", {})

            def on_start(info):
                harness.upstream_calls.append({"kind": "start", "info": info})
                if upstream.get("startThrows"):
                    raise RuntimeError(upstream["startThrows"])

            def on_process(event):
                harness.upstream_calls.append({"kind": "process", "ev": event})
                if upstream.get("processThrows"):
                    raise RuntimeError("upstream process observer failed")

            run_options = {"onExecutorStart": on_start, "onProcessEvent": on_process}
        result = asyncio.run(session.run(run_options))
        return {"action": action, "ok": True, "value": result, "state": session.state}
    if action == "snapshot":
        return {"action": action, "ok": True, "value": session.snapshot(), "state": session.state}
    raise AssertionError(f"unknown action {action}")


class SupervisorSessionParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(FIX.read_text())

    def _run(self, row: dict):
        harness = _Scenario(row)
        session = create_supervisor_session(dec(row["scenario"]["input"]), harness.options())
        actions = []
        for action in row["scenario"]["actions"]:
            try:
                actions.append(_run_action(session, action, harness))
            except Exception as error:  # noqa: BLE001 - the fixture records the source's thrown message and name
                name = "SupervisorSessionBuildError" if isinstance(error, SupervisorSessionBuildError) else "Error"
                actions.append({"action": action, "threw": str(error), "name": name, "state": session.state})
        return session, harness, actions

    def test_every_scenario_matches_the_source(self):
        for row in self.data["rows"]:
            with self.subTest(row=row["id"]):
                session, harness, actions = self._run(row)
                expected_actions = row["actions"]
                self.assertEqual(len(actions), len(expected_actions))
                for got, want in zip(actions, expected_actions):
                    got_norm = strip(got)
                    want_norm = strip(dec(want))
                    if "value" in want_norm and isinstance(want_norm["value"], dict) and "supervisorLifecycle" in want_norm["value"]:
                        got_norm["value"] = strip(got_norm["value"])
                    self.assertEqual(got_norm, want_norm)
                self.assertEqual(session.state, row["finalState"])
                self.assertEqual(strip(session.snapshot()), strip(dec(row["snapshot"])))
                self.assertEqual(strip(harness.on_event_calls), strip(dec(row["onEventCalls"])))
                self.assertEqual(harness.adapter_calls, row["adapterCalls"])
                self.assertEqual(strip(harness.supervise_calls), strip(dec(row["superviseCalls"])))
                self.assertEqual(strip(harness.upstream_calls), strip(dec(row["upstreamCalls"])))

    def test_observers_that_throw_never_change_the_outcome(self):
        row = next(r for r in self.data["rows"] if r["id"] == "onevent-throws-swallowed")
        session, _, actions = self._run(row)
        self.assertEqual(session.state, "COMPLETED")
        self.assertEqual(actions[-1]["state"], "COMPLETED")

    def test_run_before_ready_is_refused_without_touching_the_supervisor(self):
        row = next(r for r in self.data["rows"] if r["id"] == "run-before-build-throws")
        session, harness, actions = self._run(row)
        self.assertEqual(actions[0]["threw"], "supervisor session is not READY (state=CREATED)")
        self.assertEqual(harness.supervise_calls, [])

    def test_fixture_covers_every_lifecycle_state(self):
        seen = set()
        for row in self.data["rows"]:
            for event in row["snapshot"]["events"] if "events" in row["snapshot"] else []:
                seen.add(event["state"])
            for action in row["actions"]:
                if "state" in action:
                    seen.add(action["state"])
        for state in ("CREATED", "BUILDING", "STARTING", "READY", "RUNNING", "COMPLETED", "FAILED"):
            self.assertIn(state, seen)


if __name__ == "__main__":
    unittest.main()
