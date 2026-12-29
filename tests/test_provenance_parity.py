"""Parity replay of smag-governance/src/provenance.mjs.

Fixtures:
* tests/fixtures/provenance_structured_parity.json: 63 rows of hashStructured, sanitizeAcceptance and
  sanitizeRuntimePolicy recorded from the source (generator: tests/fixtures/provenance_generators/gen-prov.mjs).
* tests/fixtures/provenance_full_parity.json: 3 full provenance records recorded with the real probes of the
  recording host (generator: gen-full.mjs). The probes are injected here with the values the source reported, so the
  composition is compared exactly; the real probes are tested separately below.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from smagx import provenance as P  # noqa: E402

FIX = Path(__file__).parent / "fixtures"


def dec(value):
    """Decode the fixture encoding: {"$undef": true} is JavaScript undefined; {"$num": "..."} is a special number."""
    if isinstance(value, list):
        return [dec(v) for v in value]
    if isinstance(value, dict):
        if "$undef" in value:
            return P.UNDEFINED
        if "$num" in value:
            return {"NaN": math.nan, "Infinity": math.inf, "-Infinity": -math.inf, "-0": -0.0}[value["$num"]]
        return {k: dec(v) for k, v in value.items()}
    return value


def _is_undefined_marker(value) -> bool:
    return isinstance(value, dict) and value.get("$undef") is True


def _assert_no_undefined(test: unittest.TestCase, value):
    test.assertFalse(_is_undefined_marker(value), "source outcome contains undefined")
    if isinstance(value, dict):
        for v in value.values():
            _assert_no_undefined(test, v)
    elif isinstance(value, list):
        for v in value:
            _assert_no_undefined(test, v)


class StructuredParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = json.loads((FIX / "provenance_structured_parity.json").read_text())["rows"]

    def test_every_recorded_row_matches(self):
        self.assertGreater(len(self.rows), 50)
        for row in self.rows:
            with self.subTest(row=row["id"]):
                value = dec(row["input"])
                fn = row["fn"]
                if fn == "hashStructured":
                    if "throws" in row["outcome"]:
                        with self.assertRaises(TypeError):
                            P.hash_structured(value)
                    else:
                        self.assertEqual(P.hash_structured(value), row["outcome"]["hash"])
                elif fn == "sanitizeAcceptance":
                    _assert_no_undefined(self, row["outcome"]["value"])
                    self.assertEqual(P.sanitize_acceptance(value), row["outcome"]["value"])
                elif fn == "sanitizeRuntimePolicy":
                    _assert_no_undefined(self, row["outcome"]["value"])
                    self.assertEqual(P.sanitize_runtime_policy(value), row["outcome"]["value"])
                else:
                    raise AssertionError(fn)

    def test_special_numbers_hash_as_json_null_and_negative_zero_as_zero(self):
        null_hash = P.hash_structured(None)
        self.assertEqual(P.hash_structured(math.nan), null_hash)
        self.assertEqual(P.hash_structured(math.inf), null_hash)
        self.assertEqual(P.hash_structured(-math.inf), null_hash)
        self.assertEqual(P.hash_structured(-0.0), P.hash_structured(0))

    def test_integers_beyond_safe_range_use_shortest_digits_like_node(self):
        self.assertEqual(P._js_number_to_string(12345678901234567890), "12345678901234567000")
        self.assertEqual(P._js_number_to_string(9007199254740993), "9007199254740992")

    def test_undefined_as_top_value_throws(self):
        with self.assertRaises(TypeError):
            P.hash_structured(P.UNDEFINED)

    def test_lone_surrogate_hashes_as_replacement_character(self):
        raw = hashlib.sha256(P.js_json_string("\ud800").encode("ascii")).hexdigest()
        self.assertEqual(P.hash_structured("\ud800"), raw)


class FullProvenanceParityTests(unittest.TestCase):
    """Composition given the probe values the source reported. Declared divergence D-PROV-2: the port names the
    runtime field ``runtimeVersion``, so its fingerprint differs from the source's ``nodeVersion`` fingerprint.
    The test checks that the difference is exactly that key name, not the hashing."""

    @classmethod
    def setUpClass(cls):
        cls.rows = json.loads((FIX / "provenance_full_parity.json").read_text())["rows"]

    def test_every_field_matches_and_fingerprint_differs_only_by_key_name(self):
        for row in self.rows:
            with self.subTest(row=row["id"]):
                expected = row["outcome"]["value"]
                env = expected["environment"]
                harness = expected["harness"]
                configuration = expected["configuration"]
                probes = {
                    "package": {"name": harness["packageName"], "version": harness["packageVersion"]},
                    "profile": env["profile"],
                    "platform": env["platform"],
                    "osRelease": env["osRelease"],
                    "arch": env["arch"],
                    "runtimeVersion": env["nodeVersion"],
                    "npmVersion": env["npmVersion"],
                    "gitVersion": env["gitVersion"],
                    "commit": harness["commit"],
                    "harnessSourceHash": harness["sourceHashSha256"],
                    "agentInstructionsHash": configuration["agentInstructionsHashSha256"],
                }
                actual = P.create_execution_provenance(dec(row["input"]), probes)

                # Every field other than the environment fingerprint equals the source's record.
                for section in ("harness", "executor", "model", "configuration"):
                    self.assertEqual(actual[section], expected[section], section)
                self.assertEqual(actual["schemaVersion"], expected["schemaVersion"])
                actual_env = dict(actual["environment"])
                source_env = dict(env)
                actual_fp = actual_env.pop("fingerprintSha256")
                source_fp = source_env.pop("fingerprintSha256")
                source_env["runtimeVersion"] = source_env.pop("nodeVersion")
                self.assertEqual(actual_env, source_env)

                # The algorithm reproduces the source fingerprint when the source key name is used ...
                with_source_key = {("nodeVersion" if k == "runtimeVersion" else k): v for k, v in actual_env.items()}
                self.assertEqual(P.hash_structured(with_source_key), source_fp)
                # ... and the port's fingerprint is the hash of its own record.
                self.assertEqual(actual_fp, P.hash_structured(actual_env))


class ProbeAndHelperTests(unittest.TestCase):
    def test_command_identity_and_optional_helpers(self):
        self.assertEqual(P.command_identity("/usr/bin/Git/"), "git")
        self.assertEqual(P.command_identity("/"), "")
        self.assertEqual(P.command_identity("   "), P.NOT_CONFIGURED)
        self.assertEqual(P.command_identity(None), P.NOT_CONFIGURED)
        self.assertEqual(P.normalize_optional_string("\u00a0x\u2028"), "x")
        self.assertEqual(P.normalize_optional_hash("A" * 64), "a" * 64)
        self.assertEqual(P.normalize_optional_hash("A" * 63), P.NOT_CONFIGURED)

    def test_argument_redaction_uses_strict_anchors_and_utf16_length(self):
        self.assertEqual(P._redact_argument_shape("abc\n"), "<arg:4>")
        self.assertEqual(P._redact_argument_shape("\U0001F600" * 70), "<arg:140>")
        self.assertEqual(P._redact_argument_shape("a" * 120), "a" * 120)
        self.assertEqual(P._redact_argument_shape("a" * 121), "<arg:121>")

    def test_real_probes_on_this_checkout(self):
        commit = P.probe_commit(str(ROOT))
        self.assertTrue(commit == P.NOT_CONFIGURED or len(commit) == 40)
        version = P.probe_version_line(["git", "--version"])
        self.assertTrue(version.startswith("git version"), version)
        agents = P.hash_file_if_present(str(ROOT / "AGENTS.md"))
        self.assertEqual(agents, hashlib.sha256((ROOT / "AGENTS.md").read_bytes()).hexdigest())
        self.assertEqual(P.hash_file_if_present(str(ROOT / "does-not-exist.md")), P.NOT_CONFIGURED)
        record = P.create_execution_provenance({}, {
            "package": {}, "profile": P.environment_profile({}), "platform": sys.platform,
            "osRelease": "test", "arch": platform_machine(), "runtimeVersion": sys.version.split()[0],
            "npmVersion": P.NOT_CONFIGURED, "gitVersion": version, "commit": commit,
            "harnessSourceHash": "0" * 64, "agentInstructionsHash": agents,
        })
        self.assertEqual(record["schemaVersion"], 1)
        self.assertEqual(record["harness"]["packageName"], P.NOT_CONFIGURED)

    def test_harness_source_hash_covers_sorted_python_sources_and_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp, "src")
            src.mkdir()
            (src / "b.py").write_text("B\n")
            (src / "a.py").write_text("A\n")
            (src / "note.txt").write_text("ignored\n")
            manifest = Path(tmp, "pyproject.toml")
            manifest.write_text("[project]\n")
            digest = hashlib.sha256()
            for name, body in [("a.py", "A\n"), ("b.py", "B\n")]:
                digest.update(name.encode() + b"\x00" + body.encode() + b"\x00")
            digest.update(b"pyproject.toml\x00" + b"[project]\n")
            self.assertEqual(P.hash_harness_sources(str(src), str(manifest)), digest.hexdigest())


def platform_machine() -> str:
    import platform

    return platform.machine()


if __name__ == "__main__":
    unittest.main()
