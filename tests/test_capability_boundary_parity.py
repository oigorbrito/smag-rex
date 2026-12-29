"""Replays the capability-boundary scenarios recorded from smag-governance/src (capability-boundary.mjs).

Each scenario rebuilds the same template tree (files and symlinks, one inside and one outside the workspace), runs the
recorded operation, and compares the outcome, the workspace tree and the outside tree after the operation.
Recorded absolute paths are stored as <WS> and <OUTSIDE> and replaced with this run's temporary directories.

ADR-0013: run-timeout-descendant is a declared divergence. The source leaves the grandchild alive; the port does not.
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.capability_boundary import (  # noqa: E402
    AbortSignal,
    BoundaryError,
    CapabilityBoundary,
)

FIXTURE = ROOT / "tests" / "fixtures" / "capability_boundary_parity.json"
METHODS = {
    "listFiles": "list_files",
    "readFile": "read_file",
    "writeFile": "write_file",
    "replaceText": "replace_text",
    "search": "search",
    "runCommand": "run_command",
    "networkRequest": "network_request",
}
DOC = json.loads(FIXTURE.read_text(encoding="utf-8"))
SCENARIOS = {entry["id"]: entry for entry in DOC["scenarios"]}


def _build_tree(base: Path, run_id: str) -> tuple:
    run = base / ("run-" + run_id)
    ws = run / "ws"
    outside = base / "outside"
    if run.exists():
        shutil.rmtree(run)
    if outside.exists():
        shutil.rmtree(outside)
    ws.mkdir(parents=True)
    outside.mkdir(parents=True)
    for rel, content in DOC["template"]["files"].items():
        path = ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="")
    for rel, target in DOC["template"]["links"].items():
        real_target = str(outside) if target == "<OUTSIDE>" else target
        os.symlink(real_target, ws / rel)
    for rel, content in DOC["template"]["outsideFiles"].items():
        (outside / rel).write_text(content, encoding="utf-8", newline="")
    return ws, outside


def _tree(directory: Path) -> list:
    """Same shape as listTree() in the recording harness: [rel, 'LINK' | 'DIR' | content]."""
    out: list = []

    def walk(current: Path) -> None:
        for name in sorted(os.listdir(current)):
            full = current / name
            rel = full.relative_to(directory).as_posix()
            if full.is_symlink():
                out.append([rel, "LINK"])
            elif full.is_dir():
                out.append([rel, "DIR"])
                walk(full)
            else:
                out.append([rel, full.read_bytes().decode("utf-8")])

    walk(directory)
    return out


def _replace_placeholders(value, ws: Path, outside: Path):
    text = json.dumps(value, ensure_ascii=False)
    text = text.replace(str(ws), "<WS>").replace(str(outside), "<OUTSIDE>")
    return json.loads(text)


def _settle_port(awaitable):
    async def run():
        try:
            return {"kind": "resolved", "value": await awaitable}
        except BoundaryError as error:
            return {"kind": "rejected", "name": "Error", "message": str(error)}

    return asyncio.run(run())


def _execute(scenario_id: str):
    entry = SCENARIOS[scenario_id]
    base = Path(tempfile.mkdtemp(prefix="cb-parity-"))
    try:
        ws, outside = _build_tree(base, scenario_id)
        options = entry["input"]
        boundary = CapabilityBoundary(
            str(ws),
            policy=options.get("policy"),
            network=options.get("network", "deny"),
            environment=options.get("environment") or {},
            sensitive_environment_keys=[],
            base_environment=dict(os.environ),
        )
        call = entry.get("call")
        if call is None:  # the pre-aborted signal scenario
            signal = AbortSignal()
            signal.abort("stop")
            outcome = _settle_port(boundary.run_command("sh", ["-c", "echo never"], 30000, signal))
        else:
            method = getattr(boundary, METHODS[call["method"]])
            outcome = _settle_port(method(*call["args"]))
        outcome = _replace_placeholders(outcome, ws, outside)
        tree = _tree(ws)
        outside_tree = _tree(outside)
        return outcome, tree, outside_tree
    finally:
        shutil.rmtree(base, ignore_errors=True)


class CapabilityBoundaryParityTests(unittest.TestCase):
    def check(self, scenario_id: str) -> None:
        entry = SCENARIOS[scenario_id]
        outcome, tree, outside_tree = _execute(scenario_id)
        self.assertEqual(outcome, entry["outcome"], scenario_id + ": outcome")
        self.assertEqual(tree, entry["treeAfter"], scenario_id + ": workspace tree after")
        self.assertEqual(outside_tree, entry["outsideAfter"], scenario_id + ": outside tree after")


def _attach():
    for scenario_id in SCENARIOS:
        if scenario_id == "run-timeout-descendant":
            continue  # divergence; see DivergenceTests

        def make(sid):
            def test(self):
                self.check(sid)

            return test

        setattr(CapabilityBoundaryParityTests, "test_" + scenario_id.replace("-", "_"), make(scenario_id))


_attach()


def _alive_sleep_count(marker: str) -> int:
    listing = subprocess.run(["ps", "-C", "sleep", "-o", "pid=,stat=,args="], capture_output=True, text=True).stdout
    return sum(1 for line in listing.splitlines() if marker in line and " Z" not in line)


def _kill_sleep(marker: str) -> None:
    listing = subprocess.run(["ps", "-C", "sleep", "-o", "pid=,args="], capture_output=True, text=True).stdout
    for line in listing.splitlines():
        if marker in line:
            try:
                os.kill(int(line.split()[0]), 9)
            except (ProcessLookupError, ValueError):
                pass


class DivergenceTests(unittest.TestCase):
    def test_timeout_stops_the_descendant_as_well(self):
        entry = SCENARIOS["run-timeout-descendant"]
        self.assertEqual(entry["descendantsAliveAfter"], 1, "recorded source value")
        base = Path(tempfile.mkdtemp(prefix="cb-desc-"))
        marker = "31.3371"
        try:
            ws, _ = _build_tree(base, "run-timeout-descendant")
            boundary = CapabilityBoundary(str(ws), base_environment=dict(os.environ))
            import time

            started = time.monotonic()
            outcome = _settle_port(boundary.run_command("sh", ["-c", "sleep " + marker + " & wait"], 200))
            elapsed = time.monotonic() - started
            self.assertEqual(outcome["value"]["kind"], "timeout")
            # The command must return near its 200 ms timeout, not when the grandchild finally exits (31 s).
            self.assertLess(elapsed, 5.0, "timeout must bound the call")
            time.sleep(0.3)
            alive = _alive_sleep_count(marker)
            self.assertEqual(alive, 0, "the port must not leave the grandchild running")
        finally:
            _kill_sleep(marker)
            shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
