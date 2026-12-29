"""Replays the SMAG MCP loopback and fixture-server scenarios recorded from smag-governance/src.

The loopback recording (tests/fixtures/openhands_mcp_loopback_parity.json) was produced by a Node HTTP client talking to
the source loopback server, so the requests are real HTTP. This test starts the Python loopback and sends the same
requests in the same order with http.client (which, unlike urllib, sends a Host header exactly as given).
Recorded workspace paths are stored as <WS>.
"""

import asyncio
import http.client
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.capability_boundary import CapabilityBoundary, AbortSignal  # noqa: E402
from smag_rex.openhands_mcp_fixture_server import OpenHandsMcpFixtureServer  # noqa: E402
from smag_rex.openhands_mcp_loopback import create_smag_mcp_loopback_server  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "openhands_mcp_loopback_parity.json"
DOC = json.loads(FIXTURE.read_text(encoding="utf-8"))
PICKED_HEADERS = ["www-authenticate", "allow", "content-type", "mcp-protocol-version", "cache-control"]


def _workspace(base: Path) -> Path:
    ws = base / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "a.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    return ws


def _send(port: int, step: dict) -> dict:
    request = step["request"]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        body = request.get("body")
        payload = None if body is None else body.encode("utf-8")
        headers = dict(request.get("headers") or {})
        if payload is not None:
            headers["Content-Length"] = str(len(payload))
        connection.request(request.get("method", "POST"), request.get("path", "/mcp"), body=payload, headers=headers)
        reply = connection.getresponse()
        text = reply.read().decode("utf-8")
        picked = {}
        for name in PICKED_HEADERS:
            value = reply.getheader(name)
            if value is not None:
                picked[name] = value
        return {"status": reply.status, "headers": picked, "body": text}
    except ConnectionRefusedError:
        return {"error": "ECONNREFUSED"}
    finally:
        connection.close()


def _comparable(recorded: dict) -> dict:
    """Recorded responses: JSON bodies are compared as parsed values, empty bodies as empty text."""
    value = {"status": recorded["status"], "headers": recorded.get("headers", {})}
    value["body"] = recorded.get("json") if recorded.get("json") is not None else (recorded.get("body") or "")
    return value


def _port_comparable(reply: dict) -> dict:
    value = {"status": reply["status"], "headers": reply["headers"]}
    text = reply["body"]
    try:
        parsed = json.loads(text) if text else None
    except ValueError:
        parsed = None
    value["body"] = parsed if parsed is not None else text
    return value


class LoopbackHttpParityTests(unittest.TestCase):
    def test_http_sequence_matches_source(self):
        base = Path(tempfile.mkdtemp(prefix="mcp-loop-"))
        server = None
        try:
            boundary = CapabilityBoundary(str(_workspace(base)), network="deny")
            server = create_smag_mcp_loopback_server(boundary=boundary, token=DOC["token"])
            port = int(server.url.split(":")[2].split("/")[0])
            for step in DOC["http"]:
                with self.subTest(step["id"]):
                    reply = _send(port, step)
                    self.assertNotIn("error", reply, step["id"])
                    recorded = step["response"]
                    self.assertEqual(_port_comparable(reply), _comparable(recorded), step["id"])
            self.assertEqual(server.snapshot_diagnostics(), DOC["diagnostics"], "diagnostics")
            self.assertEqual(server.snapshot_trajectory(), DOC["trajectory"], "trajectory")
            self.assertTrue(server.get_client_config()["headers"]["Authorization"].startswith("Bearer "))
        finally:
            if server is not None:
                server.close()
            shutil.rmtree(base, ignore_errors=True)

    def test_closed_server_refuses_clients_and_config(self):
        base = Path(tempfile.mkdtemp(prefix="mcp-close-"))
        try:
            boundary = CapabilityBoundary(str(_workspace(base)), network="deny")
            server = create_smag_mcp_loopback_server(boundary=boundary, token=DOC["token"])
            port = int(server.url.split(":")[2].split("/")[0])
            server.close()
            with self.assertRaises(RuntimeError) as ctx:
                server.get_client_config()
            self.assertEqual(str(ctx.exception), DOC["afterClose"]["clientConfigAfterClose"])
            reply = _send(port, {"request": {"headers": {"Authorization": "Bearer " + DOC["token"], "Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Host": "127.0.0.1", "MCP-Protocol-Version": DOC["protocolVersion"]}, "body": '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}'}})
            self.assertEqual(reply, {"error": DOC["afterClose"]["request"]})
        finally:
            shutil.rmtree(base, ignore_errors=True)


class FixtureServerParityTests(unittest.TestCase):
    def test_fixture_cases(self):
        base = Path(tempfile.mkdtemp(prefix="mcp-fixture-"))
        try:
            boundary = CapabilityBoundary(str(_workspace(base)), network="deny")
            for case in DOC["fixture"]:
                with self.subTest(case["id"]):
                    server = OpenHandsMcpFixtureServer(boundary=boundary)
                    signal = None
                    if case["id"] == "fixture-pre-aborted":
                        signal = AbortSignal()
                        signal.abort("stop")
                        message = {"jsonrpc": "2.0", "id": 8, "method": "tools/list"}
                    else:
                        message = case["request"]
                    outcome = _settle(server, message, signal)
                    # Recorded messages carry <WS> for the workspace; substitute the live path before comparing.
                    expected = json.loads(json.dumps(case["outcome"]).replace("<WS>", str(base / "ws")))
                    self.assertEqual(outcome, expected, case["id"])
        finally:
            shutil.rmtree(base, ignore_errors=True)


def _settle(server, message, signal):
    async def run():
        try:
            value = await server.request(message, signal=signal)
            return {"kind": "resolved", "value": value}
        except Exception as error:  # noqa: BLE001
            name = getattr(error, "name", None) or ("TypeError" if isinstance(error, TypeError) else "Error")
            return {"kind": "rejected", "name": name, "message": str(error)}

    return asyncio.run(run())


class ConstructorParityTests(unittest.TestCase):
    def test_constructor_cases(self):
        for case in DOC["ctor"]:
            with self.subTest(case["id"]):
                kwargs = {"max_body_bytes": 0} if case["id"] == "ctor-max-body-zero" else (
                    {"max_body_bytes": 1.5} if case["id"] == "ctor-max-body-fraction" else {"token": "short"})

                class Dummy:
                    async def handle(self, message):
                        return None

                    def snapshot_trajectory(self):
                        return {}

                try:
                    create_smag_mcp_loopback_server(handler=Dummy(), **kwargs)
                    outcome = {"kind": "resolved"}
                except Exception as error:  # noqa: BLE001
                    name = "TypeError" if isinstance(error, TypeError) else "Error"
                    outcome = {"kind": "rejected", "name": name, "message": str(error)}
                self.assertEqual(outcome, case["outcome"])


if __name__ == "__main__":
    unittest.main()
