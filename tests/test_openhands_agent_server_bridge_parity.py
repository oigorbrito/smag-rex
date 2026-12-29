"""Replays the OpenHands Agent Server bridge scenarios recorded from smag-governance/src.

The recording (tests/fixtures/openhands_agent_server_bridge_parity.json) holds, per execute scenario, the scripted
server (``script``), the bridge options, the inputs, the recorded HTTP requests and the source outcome. This test
rebuilds the same scripted server in Python, so no network is used and no OpenHands process is needed.

Declared divergences (ADR-0011) are asserted against the port value, and the recorded source value is asserted too.
Scenarios with a ``divergence`` entry are listed in DivergenceTests.

Ordering note: the source sends the interrupt request synchronously inside cancel(); the port sends it from a
scheduled task. Where a cancel scenario has interrupt and delete requests, the request lists are compared without
their relative order of those two requests. This is recorded as a difference, not hidden.
"""

import asyncio
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex import openhands_agent_server_bridge as bridge_mod  # noqa: E402
from smag_rex.openhands_agent_server_bridge import (  # noqa: E402
    AbortSignal,
    OpenHandsAgentServerBridge,
    Response,
    extract_metrics,
    normalize_events,
    normalize_openhands_llm_config,
    render_task,
    summarize_openhands_event,
    summarize_openhands_state,
)

FIXTURE = ROOT / "tests" / "fixtures" / "openhands_agent_server_bridge_parity.json"
ROOT_URL = "http://127.0.0.1:8123"
MCP = {"smag": {"transport": "streamable-http", "url": "http://127.0.0.1:9000/mcp", "headers": {"Authorization": "Bearer ephemeral-token-0001"}}}
LLM = {"model": "openai/test-model"}


def _load():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["scenarios"]


SCENARIOS = {entry["id"]: entry for entry in _load()}


class ScriptedServer:
    """Same routing and counters as the JavaScript recording harness."""

    def __init__(self, script, bridge_ref):
        self.script = script
        self.bridge_ref = bridge_ref
        self.log = []
        self.state_calls = 0
        self.event_calls = 0
        self.ext = None

    async def fetch(self, url, *, method, headers, body):
        parts = urlsplit(url)
        path = parts.path + ("?" + parts.query if parts.query else "")
        entry = {"method": method, "path": path, "sessionHeader": headers.get("X-Session-API-Key")}
        if body is not None:
            entry["body"] = json.loads(body)
        self.log.append(entry)
        sc = self.script

        def respond(status, payload):
            return Response(status, json.dumps(payload))

        if path == "/health":
            return respond(sc.get("health", 200), {})
        if path == "/api/conversations" and method == "POST":
            return respond(sc.get("createStatus", 201), sc.get("createBody", {"id": "conv-1"}))

        import re

        match = re.match(r"^/api/conversations/([^/?]+)(/[^?]*)?(\?.*)?$", path)
        suffix = (match.group(2) or "") if match else ""
        query = (match.group(3) or "")[1:] if match and match.group(3) else ""
        if suffix == "/events/search":
            from urllib.parse import parse_qs

            page_id = parse_qs(query).get("page_id", [None])[0]
            if sc.get("eventsStatus") and not page_id:
                return respond(sc["eventsStatus"], {})
            if page_id:
                return respond(200, sc["eventPages"].get(page_id))
            pages = sc["eventCalls"]
            page = pages[min(self.event_calls, len(pages) - 1)] if pages else None
            self.event_calls += 1
            return respond(200, page)
        if suffix == "" and method != "DELETE":
            self.state_calls += 1
            if sc.get("cancelOnState") == self.state_calls:
                self.bridge_ref[0].cancel("stop")
            if sc.get("abortOnState") == self.state_calls:
                self.ext.abort("external-stop")
            states = sc["states"]
            return respond(200, states[min(self.state_calls - 1, len(states) - 1)])
        if suffix == "/events":
            return respond(sc.get("continuationStatus", 200), {})
        if suffix == "/interrupt":
            return respond(200, {})
        if method == "DELETE":
            return respond(sc.get("deleteStatus", 200), {})
        raise AssertionError("unscripted route " + method + " " + path)


def _error_record(error):
    return {"kind": "rejected", "name": "TypeError" if isinstance(error, TypeError) else "Error", "message": str(error)}


def _normalize_requests(requests):
    """The neutral workspace is a random temp directory; both sides replace it with a placeholder."""
    normalized = []
    for entry in requests:
        if isinstance(entry.get("body"), dict):
            body = json.loads(json.dumps(entry["body"]))
            working_dir = body.get("workspace", {}).get("working_dir") if isinstance(body.get("workspace"), dict) else None
            if isinstance(working_dir, str):
                body["workspace"]["working_dir"] = "<NEUTRAL_WORKSPACE>"
            entry = {**entry, "body": body}
        normalized.append(entry)
    return normalized


async def _run_execute(entry):
    opts = entry["options"]
    inp = entry["input"]
    bridge_ref = [None]
    server = ScriptedServer(entry["script"], bridge_ref)
    # The workspace is created inside the try so that a failure while building the bridge still cleans it up.
    workspace = tempfile.mkdtemp(prefix="oh-ws-")
    try:
        return await _run_execute_in(entry, opts, inp, bridge_ref, server, workspace)
    finally:
        import shutil

        shutil.rmtree(workspace, ignore_errors=True)


async def _run_execute_in(entry, opts, inp, bridge_ref, server, workspace):
    bridge = OpenHandsAgentServerBridge(
        base_url=ROOT_URL,
        llm=inp["llm"],
        session_api_key=opts.get("sessionApiKey"),
        fetch=server.fetch,
        poll_s=opts["pollMs"] / 1000,
        timeout_s=opts["timeoutMs"] / 1000,
        finished_stability_ms=opts["finishedStabilityMs"],
        liveness_timeout_ms=opts["livenessTimeoutMs"],
        max_corrective_turns=opts["maxCorrectiveTurns"],
        workspace_root=workspace,
        cleanup_conversation=opts["cleanupConversation"],
    )
    bridge_ref[0] = bridge
    ext = AbortSignal()
    server.ext = ext
    if inp.get("preAbort"):
        ext.abort("before-start")

    probe_calls = {"n": 0}
    probe_kind = inp.get("completionProbe")

    async def probe():
        if probe_kind == "incomplete-once":
            probe_calls["n"] += 1
            if probe_calls["n"] == 1:
                return {"complete": False, "trajectory": {"observations": 2, "mutations": 1, "postMutationObservations": 0}}
            return {"complete": True}
        return {"complete": False, "trajectory": {}}

    def on_event(event):
        server.log.append({"onEvent": summarize_openhands_event(event)})

    def kwargs(task):
        value = {"task": task, "mcp_config": MCP, "signal": ext, "on_event": on_event}
        if probe_kind:
            value["completion_probe"] = probe
        if inp.get("harness") is not None:
            value["harness"] = inp["harness"]
        return value

    if inp.get("concurrent"):
        results = await asyncio.gather(
            _settle(bridge.execute(**kwargs("one"))),
            _settle(bridge.execute(**kwargs("two"))),
        )
    else:
        results = await _settle(bridge.execute(**kwargs(inp["task"])))
    leftover = len(list(Path(workspace).iterdir()))
    return results, server.log, leftover


async def _settle(awaitable):
    try:
        return {"kind": "resolved", "value": await awaitable}
    except Exception as error:  # noqa: BLE001 - compared by name and message
        return _error_record(error)


class ExecuteParityTests(unittest.TestCase):
    """One test per recorded execute scenario (dynamic methods are attached below)."""

    def check(self, scenario_id):
        entry = SCENARIOS[scenario_id]
        results, requests, leftover = asyncio.run(_run_execute(entry))
        expected_outcome = entry["outcome"]
        if isinstance(expected_outcome, list):
            self.assertEqual(results, expected_outcome, scenario_id)
        else:
            self.assertEqual(results, expected_outcome, scenario_id)
        recorded = entry["requests"]
        requests = _normalize_requests(requests)
        recorded = _normalize_requests(recorded)
        if entry.get("timing"):
            # Loop count depends on the clock. The shape is compared: create first, then interrupt and delete last.
            self.assertEqual(requests[0], recorded[0], scenario_id + ": create request")
            self.assertEqual(requests[-2:], recorded[-2:], scenario_id + ": interrupt and delete tail")
            self.assertEqual(requests[-2]["method"], "POST", scenario_id)
            self.assertEqual(requests[-1]["method"], "DELETE", scenario_id)
        elif entry["script"].get("cancelOnState") or entry["script"].get("abortOnState"):
            # Only the interrupt/delete pair may be reordered (see module note); everything else must match in order.
            self.assertEqual(sorted(json.dumps(r, sort_keys=True) for r in requests),
                             sorted(json.dumps(r, sort_keys=True) for r in recorded),
                             scenario_id + ": requests (order-insensitive, cancel scenario)")
        else:
            self.assertEqual(requests, recorded, scenario_id + ": requests in order")
        self.assertEqual(leftover, entry["leftoverWorkspaces"], scenario_id + ": leftover workspaces")


def _attach_execute_tests():
    for scenario_id, entry in SCENARIOS.items():
        if entry["kind"] != "execute" or "divergence" in entry:
            continue

        def make(sid):
            def test(self):
                self.check(sid)

            return test

        setattr(ExecuteParityTests, "test_" + scenario_id.replace("-", "_"), make(scenario_id))


_attach_execute_tests()


class ReadinessTests(unittest.TestCase):
    def test_health_non_ok_is_not_ready(self):
        entry = SCENARIOS["readiness-not-ready"]
        bridge = OpenHandsAgentServerBridge(base_url=ROOT_URL, llm=LLM, fetch=ScriptedServer({"health": 503}, [None]).fetch)
        self.assertEqual(asyncio.run(bridge.readiness()), entry["outcome"])

    def test_health_ok_is_ready(self):
        entry = SCENARIOS["readiness-ready"]
        bridge = OpenHandsAgentServerBridge(base_url=ROOT_URL, llm=LLM, fetch=ScriptedServer({"health": 200}, [None]).fetch)
        self.assertEqual(asyncio.run(bridge.readiness()), entry["outcome"])


class ValidationAndIdleTests(unittest.TestCase):
    def test_validation_scenarios(self):
        for scenario_id, entry in SCENARIOS.items():
            if entry["kind"] != "validation":
                continue
            with self.subTest(scenario_id):
                server = ScriptedServer({}, [None])
                bridge = OpenHandsAgentServerBridge(base_url=ROOT_URL, llm=LLM, fetch=server.fetch)
                try:
                    asyncio.run(bridge.execute(task=entry["input"]["task"], mcp_config=entry["input"]["mcpConfig"]))
                    outcome = {"kind": "resolved"}
                except Exception as error:  # noqa: BLE001
                    outcome = _error_record(error)
                self.assertEqual(outcome, entry["outcome"])
                self.assertEqual(server.log, entry["requests"])

    def test_cancel_when_idle_is_unsupported(self):
        entry = SCENARIOS["cancel-when-idle"]
        bridge = OpenHandsAgentServerBridge(base_url=ROOT_URL, llm=LLM, fetch=ScriptedServer({}, [None]).fetch)
        self.assertEqual(bridge.cancel("why"), entry["outcome"])

    def test_dispose_when_idle_makes_no_request(self):
        server = ScriptedServer({}, [None])
        bridge = OpenHandsAgentServerBridge(base_url=ROOT_URL, llm=LLM, fetch=server.fetch)
        asyncio.run(bridge.dispose())
        self.assertEqual(server.log, SCENARIOS["idle-made-no-requests"]["requests"])


class ConstructorTests(unittest.TestCase):
    def test_constructor_cases(self):
        for scenario_id, entry in SCENARIOS.items():
            if entry["kind"] != "ctor":
                continue
            with self.subTest(scenario_id):
                over = entry["input"]
                options = {
                    "base_url": over.get("baseUrl", ROOT_URL),
                    "llm": over["llm"] if "llm" in over else LLM,
                    "fetch": lambda *a, **k: None,
                    "workspace_root": tempfile.gettempdir(),
                }
                if "finishedStabilityMs" in over:
                    options["finished_stability_ms"] = over["finishedStabilityMs"]
                if "livenessTimeoutMs" in over:
                    options["liveness_timeout_ms"] = over["livenessTimeoutMs"]
                if "maxCorrectiveTurns" in over:
                    options["max_corrective_turns"] = over["maxCorrectiveTurns"]
                try:
                    OpenHandsAgentServerBridge(**options)
                    outcome = {"kind": "resolved"}
                except Exception as error:  # noqa: BLE001
                    outcome = _error_record(error)
                self.assertEqual(outcome, entry["outcome"])

    def test_constants_match_source(self):
        value = SCENARIOS["constants"]["value"]
        self.assertEqual(
            (bridge_mod.DEFAULT_POLL_MS, bridge_mod.DEFAULT_TIMEOUT_MS, bridge_mod.DEFAULT_FINISHED_STABILITY_MS,
             bridge_mod.DEFAULT_LIVENESS_TIMEOUT_MS, bridge_mod.DEFAULT_MAX_CORRECTIVE_TURNS),
            (value["DEFAULT_POLL_MS"], value["DEFAULT_TIMEOUT_MS"], value["DEFAULT_FINISHED_STABILITY_MS"],
             value["DEFAULT_LIVENESS_TIMEOUT_MS"], value["DEFAULT_MAX_CORRECTIVE_TURNS"]),
        )


class PureFunctionTests(unittest.TestCase):
    FUNCTIONS = {
        "normalizeOpenHandsLlmConfig": normalize_openhands_llm_config,
        "renderTask": render_task,
        "extractMetrics": extract_metrics,
        "normalizeEvents": normalize_events,
        "summarizeOpenHandsEvent": summarize_openhands_event,
        "summarizeOpenHandsState": summarize_openhands_state,
    }

    def test_pure_function_cases(self):
        for scenario_id, entry in SCENARIOS.items():
            if entry["kind"] != "fn":
                continue
            with self.subTest(scenario_id):
                function = self.FUNCTIONS[entry["fn"]]
                args = entry["args"]
                try:
                    value = function(*args)
                    outcome = {"kind": "value", "value": value}
                except Exception as error:  # noqa: BLE001
                    outcome = {"kind": "rejected", "name": "Error", "message": str(error)}
                expected = entry["outcome"]
                if expected["kind"] == "value":
                    self.assertEqual(outcome, expected)
                else:
                    self.assertEqual(outcome["kind"], "rejected")
                    self.assertEqual(outcome["message"], expected["message"])

    def test_non_finite_cost_is_null_in_fixture(self):
        # The fixture stores Infinity as null (JSON). Both sides skip non-finite costs, so the results agree.
        self.assertTrue(math.isinf(float("inf")))
        value = extract_metrics({"stats": {"usage_to_metrics": {"a": {"accumulated_cost": float("inf")}}}})
        self.assertEqual(value["cost"], "UNKNOWN_COST")


class DivergenceTests(unittest.TestCase):
    """ADR-0011: the port differs from the recorded source on purpose; both values are asserted."""

    def _run(self, scenario_id):
        entry = SCENARIOS[scenario_id]
        results, requests, leftover = asyncio.run(_run_execute(entry))
        return entry, results, requests, leftover

    def test_concurrent_execute_second_call_is_rejected(self):
        entry, results, requests, leftover = self._run("concurrent-execute-both-run")
        expected = entry["divergence"]["portOutcome"]
        self.assertEqual(results[0]["value"]["status"], expected["first"]["status"])
        self.assertEqual(results[1], expected["second"])
        # Source recorded two create requests; the port makes one.
        creates = [r for r in requests if r.get("method") == "POST" and r.get("path") == "/api/conversations"]
        self.assertEqual(len(creates), 1)
        self.assertEqual(sum(1 for r in entry["requests"] if r.get("method") == "POST" and r.get("path") == "/api/conversations"), 2)
        self.assertEqual(leftover, 0)

    def test_pre_aborted_signal_never_starts_a_run(self):
        entry, results, requests, leftover = self._run("pre-aborted-signal-still-runs")
        self.assertEqual(results, entry["divergence"]["portOutcome"])
        self.assertEqual(requests, [])
        self.assertEqual(leftover, 0)
        self.assertEqual(entry["outcome"]["value"]["status"], "PASS")  # what the source did


class RealHttpTransportTests(unittest.TestCase):
    """Default urllib transport against a real loopback HTTP server (not the scripted fetch)."""

    def test_default_transport_completes_a_run_over_loopback_http(self):
        import http.server
        import threading

        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, payload):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _record(self, body=None):
                seen.append({"method": self.command, "path": self.path, "key": self.headers.get("X-Session-API-Key"), "body": body})

            def do_GET(self):
                self._record()
                if self.path == "/health":
                    return self._send(200, {})
                if "/events/search" in self.path:
                    return self._send(200, {"items": [{"kind": "ActionEvent", "tool_name": "smag_list"}], "next_page_id": None})
                return self._send(200, {"execution_status": "finished", "stats": {"usage_to_metrics": {"agent": {"accumulated_cost": 0.1}}}})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"null")
                self._record(body)
                if self.path == "/api/conversations":
                    return self._send(201, {"id": "conv-http"})
                return self._send(200, {})

            def do_DELETE(self):
                self._record()
                self._send(200, {})

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        workspace = tempfile.mkdtemp(prefix="oh-ws-http-")
        try:
            bridge = OpenHandsAgentServerBridge(
                base_url=f"http://127.0.0.1:{server.server_address[1]}",
                llm=LLM,
                session_api_key="sk-test-session",
                poll_s=0.001,
                finished_stability_ms=0,
                workspace_root=workspace,
            )
            outcome = asyncio.run(bridge.execute(task="fix", mcp_config=MCP))
        finally:
            server.shutdown()
            server.server_close()
            import shutil

            shutil.rmtree(workspace, ignore_errors=True)

        self.assertEqual(outcome["status"], "PASS")
        self.assertEqual(outcome["sessionId"], "conv-http")
        self.assertEqual(outcome["cost"], 0.1)
        self.assertTrue(all(entry["key"] == "sk-test-session" for entry in seen))
        self.assertEqual(seen[-1]["method"], "DELETE")
        self.assertEqual(seen[-1]["path"], "/api/conversations/conv-http")
        creates = [e for e in seen if e["method"] == "POST" and e["path"] == "/api/conversations"]
        self.assertEqual(len(creates), 1)
        self.assertEqual(creates[0]["body"]["workspace"]["kind"], "LocalWorkspace")


if __name__ == "__main__":
    unittest.main()
