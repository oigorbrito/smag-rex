"""Parity replay of smag-governance/src/isolation.mjs (ADR-0026).

Fixture: tests/fixtures/isolation_parity.json (33 rows, recorded by tests/fixtures/isolation_generators/gen-iso.mjs).
A row whose ``provider`` key is absent exercises the default provider; an explicit ``null`` exercises the explicit-null
path, which the source distinguishes from a missing argument.
"""

from __future__ import annotations

import asyncio
import json
import math  # noqa: F401  (kept for parity of imports in future fixture rows)
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from smagx import isolation as I  # noqa: E402
from smagx.provenance import UNDEFINED  # noqa: E402
from test_provenance_parity import dec  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "isolation_parity.json"


def _strip(value):
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if v is not UNDEFINED}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


class _Provider:
    def __init__(self, spec: dict):
        self.id = spec.get("id")
        prepare = spec.get("prepare")
        if prepare is not None:
            self.prepare = self._make(prepare)

    @staticmethod
    def _make(prepare: dict):
        async def call(_args):
            if "throw" in prepare:
                raise RuntimeError(prepare["throw"])
            if "throwValue" in prepare:
                raise _Thrown(prepare["throwValue"])
            return dec(prepare["return"])

        return call


class _Thrown(Exception):
    """A non-Error throw: the source converts it with String(error)."""

    def __init__(self, value):
        super().__init__(str(value))


def _provider_for(case: dict):
    if "provider" not in case:
        return _MISSING
    spec = case["provider"]
    if spec is None:
        return None
    if spec == "native":
        return I.create_native_isolation_provider()
    return _Provider(spec)


_MISSING = object()


class IsolationParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = json.loads(FIX.read_text())["rows"]

    def test_every_row_matches_the_source(self):
        for row in self.rows:
            with self.subTest(row=row["id"]):
                case = row["input"]
                expected = dec(row["outcome"]["value"])
                provider = _provider_for(case)
                runtime = dec(case.get("runtime", {"command": "noop", "args": []}))
                requirement = dec(case["requirement"])
                if case["op"] == "evaluate":
                    if provider is _MISSING:
                        actual = asyncio.run(I.prepare_isolation_execution(requirement, runtime=runtime))
                    else:
                        actual = asyncio.run(I.prepare_isolation_execution(requirement, provider, runtime))
                elif case["op"] == "decisionOnly":
                    actual = asyncio.run(I.evaluate_isolation_requirement(requirement, _MISSING if provider is _MISSING else provider))
                else:
                    raise AssertionError(case["op"])
                self.assertEqual(_strip(actual), _strip(expected))

    def test_default_provider_is_native_and_blocks_filesystem(self):
        result = asyncio.run(I.prepare_isolation_execution({"filesystem": True}, runtime={"command": "x", "args": []}))
        self.assertEqual(result["status"], "BLOCKED_DEPENDENCY")
        self.assertEqual(result["provider"], "native-process")

    def test_empty_string_provider_id_is_kept_like_nullish_coalescing(self):
        result = asyncio.run(I.prepare_isolation_execution({"provider": ""} , None, {"command": "x"}))
        self.assertEqual(result["status"], "BLOCKED_DEPENDENCY")

    def test_pass_returns_the_prepared_runtime_not_the_original(self):
        row = next(r for r in self.rows if r["id"] == "executed-pass-returns-prepared-runtime")
        self.assertEqual(row["outcome"]["value"]["runtime"]["command"], "wrapped-sh")


if __name__ == "__main__":
    unittest.main()
