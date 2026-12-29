"""Replays the OpenHands runtime adapter scenarios recorded from smag-governance/src/openhands-runtime-adapter.mjs.

The fixture (tests/fixtures/openhands_runtime_adapter_parity.json) was produced by running the source adapter with
scripted bridges. Each scripted behaviour (submit, hang, throw, ...) is implemented identically here, so the comparison
measures the adapter, not the bridge. ``submit`` makes real MCP HTTP calls to the loopback endpoint the adapter started.

Two scenarios are declared divergences (ADR-0015). For those the source outcome is kept in the fixture as evidence,
and the test asserts both the port's value and the recorded source value.
"""

import asyncio
import http.client
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.openhands_agent_server_bridge import AbortSignal  # noqa: E402
from smag_rex.openhands_runtime_adapter import (  # noqa: E402
    ACTIVE_MESSAGE,
    assert_loopback_agent_server,
    create_openhands_agent_server_runtime_adapter,
    create_openhands_runtime_adapter,
)

FIXTURE = ROOT / "tests" / "fixtures" / "openhands_runtime_adapter_parity.json"
DOC = json.loads(FIXTURE.read_text(encoding="utf-8"))
SCEN = {s["id"]: s for s in DOC["scenarios"]}
PROTO = "2025-06-18"


def _mcp(smag: dict, calls: list) -> None:
    """Real MCP handshake and tools/call over HTTP, as the Node submit behaviour does."""
    parts = urlsplit(smag["url"])
    connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
    try:
        def post(body: dict, with_version: bool) -> None:
            payload = json.dumps(body).encode("utf-8")
            headers = {
                "Authorization": smag["headers"]["Authorization"],
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "Content-Length": str(len(payload)),
            }
            if with_version:
                headers["MCP-Protocol-Version"] = PROTO
            connection.request("POST", parts.path, body=payload, headers=headers)
            reply = connection.getresponse()
            reply.read()

        post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": PROTO, "clientInfo": {"name": "rt-parity", "version": "1.0.0"}, "capabilities": {}}}, False)
        post({"jsonrpc": "2.0", "method": "notifications/initialized"}, True)
        msg_id = 10
        for call in calls:
            post({"jsonrpc": "2.0", "id": msg_id, "method": "tools/call",
                  "params": {"name": call["name"], "arguments": call["args"]}}, True)
            msg_id += 1
    finally:
        connection.close()


class FakeBridge:
    def __init__(self, behaviour: str, *, readiness=None, no_execute: bool = False) -> None:
        self.behaviour = behaviour
        self.log = {"executeCalls": 0, "cancelReasons": [], "disposeCalls": 0,
                    "signalAbortedAtStart": None, "hasHarness": None, "task": None, "mcpKeys": None}
        self._readiness = readiness
        if readiness is not None:
            self.readiness = readiness
        if no_execute:
            self.execute = None  # type: ignore[assignment]

    async def execute(self, *, task, mcp_config, harness=None, signal=None, on_event=None, completion_probe=None):
        self.log["executeCalls"] += 1
        self.log["signalAbortedAtStart"] = signal.aborted
        self.log["hasHarness"] = True
        self.log["task"] = task
        self.log["mcpKeys"] = sorted(mcp_config.keys())
        b = self.behaviour
        if b == "submit":
            _mcp(mcp_config["smag"], [{"name": "smag_submit", "args": {"summary": "done"}}])
            return {"ok": True}
        if b == "submit-usage":
            _mcp(mcp_config["smag"], [{"name": "smag_submit", "args": {"summary": "done"}}])
            return {"ok": True, "status": "PASS", "usage": {"input_tokens": 3}, "cost": "0.01"}
        if b == "no-submit":
            return {"ok": True}
        if b == "cancel-report":
            return {"cancelled": True}
        if b == "timeout":
            return {"timeout": True}
        if b == "failed":
            return {"ok": False}
        if b == "throw":
            raise RuntimeError("boom")
        if b == "hang":
            await asyncio.Event().wait()
        if b == "wait-for-signal":
            await signal.wait()
            return {"cancelled": True}
        if b == "respect-signal-submit":
            if signal.aborted:
                return {"status": "CANCELLED", "sessionId": None, "usage": None, "cost": "UNKNOWN_COST"}
            _mcp(mcp_config["smag"], [{"name": "smag_submit", "args": {"summary": "done"}}])
            return {"ok": True}
        raise AssertionError("unknown behaviour " + b)

    def cancel(self, reason):
        self.log["cancelReasons"].append(reason)

    async def dispose(self):
        self.log["disposeCalls"] += 1


BOUND_S = 10  # a hang must surface as a failure, not as a suspended test run


def _bounded(coro):
    return asyncio.wait_for(coro, BOUND_S)


def _json(value):
    return json.loads(json.dumps(value))


def _settle(coro):
    async def run():
        try:
            return {"kind": "resolved", "value": _json(await coro)}
        except Exception as error:  # noqa: BLE001
            return {"kind": "rejected", "message": str(error)}
    return run()


async def _wait_until(predicate, attempts: int = 2000):
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0.002)
    raise AssertionError("condition not reached")


def _workspace(base: Path) -> str:
    ws = base / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "a.txt").write_text("alpha\n", encoding="utf-8")
    return str(ws)


def _adapter(behaviour: str, *, readiness=None, no_execute: bool = False, **extra):
    holder = {}

    async def create_bridge(_context):
        bridge = FakeBridge(behaviour, readiness=readiness, no_execute=no_execute)
        holder["bridge"] = bridge
        return bridge

    adapter = create_openhands_runtime_adapter(
        version="1.49.2", provider="prov", model="mdl", create_bridge=create_bridge, **extra)
    return adapter, holder


def _bridge_view(log: dict, keys=("executeCalls", "cancelReasons", "disposeCalls", "signalAbortedAtStart", "hasHarness", "task", "mcpKeys")) -> dict:
    return {k: log[k] for k in keys}


class RuntimeAdapterParityTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="rt-parity-"))

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def _expected(self, scenario_id: str) -> dict:
        return SCEN[scenario_id]

    def _assert_bridge(self, scenario: dict, bridge: FakeBridge):
        self.assertEqual(_bridge_view(bridge.log), _bridge_view(scenario["bridge"]))

    def _run(self, coro):
        return asyncio.run(coro)

    # ---- construction and identity -------------------------------------------------------------

    def test_factory_requires_create_bridge(self):
        scenario = self._expected("factory-requires-createBridge")
        with self.assertRaises(TypeError) as ctx:
            create_openhands_runtime_adapter()
        self.assertEqual({"kind": "rejected", "message": str(ctx.exception)}, scenario["outcome"])

    def test_identity_and_contract_version(self):
        scenario = self._expected("identity")
        adapter, _ = _adapter("submit")
        self.assertEqual({"identity": dict(adapter.identity), "contractVersion": adapter.contractVersion},
                         scenario["outcome"]["value"])

    def test_bridge_without_execute_is_rejected_at_prepare(self):
        scenario = self._expected("bridge-without-execute")
        adapter, _ = _adapter("submit", no_execute=True)
        outcome = self._run(_settle(adapter.prepare({})))
        self.assertEqual(outcome, scenario["outcome"])

    # ---- readiness -------------------------------------------------------------------------------

    def test_readiness_default_is_ready(self):
        scenario = self._expected("readiness-default")

        async def scenario_run():
            adapter, _ = _adapter("submit")
            await adapter.build({})
            return await _settle(adapter.readiness({}))

        self.assertEqual(self._run(scenario_run()), scenario["outcome"])

    def test_readiness_reports_not_ready_from_bridge(self):
        scenario = self._expected("readiness-not-ready")

        async def not_ready():
            return {"status": "NOT_READY", "reason": "health 503"}

        async def scenario_run():
            adapter, _ = _adapter("submit", readiness=not_ready)
            await adapter.build({})
            return await _settle(adapter.readiness({}))

        self.assertEqual(self._run(scenario_run()), scenario["outcome"])

    # ---- ordering and input validation ----------------------------------------------------------

    def test_execute_before_build_is_rejected(self):
        scenario = self._expected("execute-before-build")

        async def scenario_run():
            adapter, _ = _adapter("submit")
            return await _settle(adapter.execute({"cwd": _workspace(self.base), "task": "t"}))

        self.assertEqual(self._run(scenario_run()), scenario["outcome"])

    def test_execute_requires_cwd(self):
        scenario = self._expected("execute-requires-cwd")

        async def scenario_run():
            adapter, _ = _adapter("submit")
            await adapter.build({})
            return await _settle(adapter.execute({"task": "t"}))

        self.assertEqual(self._run(scenario_run()), scenario["outcome"])

    def test_execute_rejects_blank_cwd(self):
        scenario = self._expected("execute-blank-cwd")

        async def scenario_run():
            adapter, _ = _adapter("submit")
            await adapter.build({})
            return await _settle(adapter.execute({"cwd": "   ", "task": "t"}))

        self.assertEqual(self._run(scenario_run()), scenario["outcome"])

    # ---- execution outcomes -----------------------------------------------------------------------

    def _execute_case(self, scenario_id: str, behaviour: str, **adapter_extra):
        scenario = self._expected(scenario_id)

        async def scenario_run():
            adapter, holder = _adapter(behaviour, **adapter_extra)
            await adapter.build({})
            outcome = await _settle(adapter.execute({
                "cwd": _workspace(self.base), "task": "task text",
                "harness": {"limits": {"maxMutations": 5}}, "policy": {},
            }))
            return outcome, holder["bridge"]

        outcome, bridge = self._run(scenario_run())
        self.assertEqual(outcome, scenario["outcome"], scenario_id)
        self._assert_bridge(scenario, bridge)

    def test_submit_passes_and_records_submit(self):
        self._execute_case("submit-pass", "submit")

    def test_usage_and_cost_are_kept(self):
        self._execute_case("submit-usage-kept", "submit-usage")

    def test_pass_without_submit_is_downgraded_to_failed(self):
        self._execute_case("no-submit-downgrades-pass", "no-submit")

    def test_cancelled_status_is_mapped(self):
        self._execute_case("bridge-cancelled-status", "cancel-report")

    def test_timeout_status_is_mapped(self):
        self._execute_case("bridge-timeout-status", "timeout")

    def test_failed_status_is_mapped(self):
        self._execute_case("bridge-failed-status", "failed")

    def test_bridge_throw_propagates_and_runtime_is_reusable(self):
        scenario = self._expected("bridge-throws-twice")

        async def scenario_run():
            adapter, holder = _adapter("throw")
            await adapter.build({})
            first = await _settle(adapter.execute({"cwd": _workspace(self.base), "task": "t"}))
            holder["bridge"].log["executeCalls"] = 0
            second = await _settle(adapter.execute({"cwd": _workspace(self.base), "task": "t2"}))
            return {"first": first, "second": second}, holder["bridge"]

        outcome, bridge = self._run(scenario_run())
        self.assertEqual(outcome, scenario["outcome"])
        self._assert_bridge(scenario, bridge)

    # ---- cancel and dispose while running -----------------------------------------------------

    def test_cancel_while_running_settles_cancelled(self):
        scenario = self._expected("cancel-while-running")

        async def scenario_run():
            adapter, holder = _adapter("hang")
            await adapter.build({})
            run = asyncio.ensure_future(adapter.execute({"cwd": _workspace(self.base), "task": "t"}))
            await _wait_until(lambda: holder["bridge"].log["executeCalls"] == 1)
            requested = adapter.cancel("user-stop")
            outcome = await _settle(_bounded(run))
            return requested, outcome, holder["bridge"]

        requested, outcome, bridge = self._run(scenario_run())
        self.assertEqual(requested, scenario["cancelRequested"])
        self.assertEqual(outcome, scenario["outcome"])
        self._assert_bridge(scenario, bridge)

    def test_cancel_when_idle_is_unsupported(self):
        scenario = self._expected("cancel-when-idle")

        async def scenario_run():
            adapter, _ = _adapter("submit")
            await adapter.build({})
            return {"kind": "resolved", "value": adapter.cancel("x")}

        self.assertEqual(self._run(scenario_run()), scenario["outcome"])

    def test_dispose_while_running_settles_disposed(self):
        scenario = self._expected("dispose-while-running")

        async def scenario_run():
            adapter, holder = _adapter("hang")
            await adapter.build({})
            run = asyncio.ensure_future(adapter.execute({"cwd": _workspace(self.base), "task": "t"}))
            await _wait_until(lambda: holder["bridge"].log["executeCalls"] == 1)
            await adapter.dispose()
            outcome = await _settle(_bounded(run))
            return outcome, holder["bridge"]

        outcome, bridge = self._run(scenario_run())
        self.assertEqual(outcome, scenario["outcome"])
        self._assert_bridge(scenario, bridge)

    def test_signal_without_listener_api_is_refused(self):
        async def scenario_run():
            adapter, _ = _adapter("submit")
            await adapter.build({})
            return await _settle(adapter.execute({"cwd": _workspace(self.base), "task": "t", "signal": object()}))

        outcome = self._run(scenario_run())
        self.assertEqual(outcome, {"kind": "rejected", "message": "OpenHands execute signal must support add_listener and remove_listener"})

    def test_external_abort_reaches_a_cooperative_bridge(self):
        scenario = self._expected("external-abort-cooperative-bridge")

        async def scenario_run():
            adapter, holder = _adapter("wait-for-signal")
            await adapter.build({})
            external = AbortSignal()
            run = asyncio.ensure_future(adapter.execute({"cwd": _workspace(self.base), "task": "t", "signal": external}))
            await _wait_until(lambda: holder["bridge"].log["executeCalls"] == 1)
            external.abort("operator")
            outcome = await _settle(_bounded(run))
            return outcome, holder["bridge"]

        outcome, bridge = self._run(scenario_run())
        self.assertEqual(outcome, scenario["outcome"])
        self._assert_bridge(scenario, bridge)

    # ---- declared divergences (ADR-0015) -------------------------------------------------------

    def test_divergence_pre_aborted_external_signal(self):
        scenario = self._expected("pre-aborted-external-signal")
        self.assertEqual(scenario["divergence"]["id"], "ADR-0015-pre-aborted")
        # Source evidence: the bridge ran and passed; the external abort was not propagated.
        self.assertEqual(scenario["outcome"]["value"]["status"], "PASS")
        self.assertEqual(scenario["bridge"]["signalAbortedAtStart"], False)

        async def scenario_run():
            adapter, holder = _adapter("respect-signal-submit")
            await adapter.build({})
            external = AbortSignal()
            external.abort("stop")
            outcome = await _settle(adapter.execute({"cwd": _workspace(self.base), "task": "t", "signal": external}))
            return outcome, holder["bridge"]

        outcome, bridge = self._run(scenario_run())
        # Port: the controller is aborted before the bridge starts, so the bridge returns CANCELLED.
        self.assertEqual(outcome["kind"], "resolved")
        self.assertEqual(outcome["value"]["status"], "CANCELLED")
        self.assertIs(bridge.log["signalAbortedAtStart"], True)
        self.assertEqual(bridge.log["executeCalls"], 1)

    def test_divergence_concurrent_execute_is_rejected(self):
        scenario = self._expected("concurrent-execute-window")
        self.assertEqual(scenario["divergence"]["id"], "ADR-0015-concurrent")
        # Source evidence: both executes ran against the same bridge.
        self.assertEqual(scenario["bridge"]["executeCalls"], 2)

        async def scenario_run():
            adapter, holder = _adapter("submit")
            await adapter.build({})
            ws = _workspace(self.base)
            first = _settle(adapter.execute({"cwd": ws, "task": "one"}))
            second = _settle(adapter.execute({"cwd": ws, "task": "two"}))
            ra, rb = await asyncio.gather(first, second)
            return [ra, rb], holder["bridge"]

        outcomes, bridge = self._run(scenario_run())
        self.assertEqual(outcomes[0]["kind"], "resolved")
        self.assertEqual(outcomes[0]["value"]["status"], "PASS")
        self.assertEqual(outcomes[1], {"kind": "rejected", "message": ACTIVE_MESSAGE})
        self.assertEqual(bridge.log["executeCalls"], 1)


class AgentServerVariantParityTests(unittest.TestCase):
    def test_identity_is_pinned_and_model_comes_from_llm(self):
        scenario = SCEN["agent-server-identity"]
        adapter = create_openhands_agent_server_runtime_adapter(
            agent_server_url="http://127.0.0.1:8000", llm={"model": "openai/gpt-x"})
        self.assertEqual({"identity": dict(adapter.identity), "contractVersion": adapter.contractVersion},
                         scenario["outcome"]["value"])

    def test_refusals_match_the_source(self):
        cases = {
            "agent-server-remote-refused": lambda: create_openhands_agent_server_runtime_adapter(
                agent_server_url="http://10.0.0.5:8000", llm={"model": "m"}),
            "agent-server-missing-url": lambda: create_openhands_agent_server_runtime_adapter(llm={"model": "m"}),
            "agent-server-invalid-url": lambda: create_openhands_agent_server_runtime_adapter(
                agent_server_url="not a url", llm={"model": "m"}),
        }
        for scenario_id, build in cases.items():
            with self.subTest(scenario_id):
                with self.assertRaises((TypeError, RuntimeError)) as ctx:
                    build()
                self.assertEqual({"kind": "rejected", "message": str(ctx.exception)}, SCEN[scenario_id]["outcome"])


class LoopbackAgentServerGuardTests(unittest.TestCase):
    def test_loopback_hosts_are_accepted(self):
        for url in ("http://127.0.0.1:8080", "http://localhost:9000/", "http://[::1]:1234"):
            with self.subTest(url=url):
                assert_loopback_agent_server(url)

    def test_remote_host_is_refused(self):
        with self.assertRaises(RuntimeError) as ctx:
            assert_loopback_agent_server("http://10.0.0.5:8000")
        self.assertIn("requires a host-local Agent Server", str(ctx.exception))

    def test_missing_or_invalid_url_is_refused(self):
        with self.assertRaises(TypeError):
            assert_loopback_agent_server("")
        with self.assertRaises(TypeError):
            assert_loopback_agent_server("not a url")


if __name__ == "__main__":
    unittest.main()
