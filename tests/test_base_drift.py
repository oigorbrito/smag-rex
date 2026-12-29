"""Tests for the canonical base drift semantics (from supervise.mjs).

tests/fixtures/base_drift_parity.json records drift decisions and ignored
observations for 14 scenarios on real directory trees. The fixture was produced
by running the original baseline functions (extracted verbatim from
smag-governance/src/supervise.mjs). Hash values are not compared, because the
source depends on readdir order and this port sorts entries.
"""

import json
import shutil
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex.base_drift import capture_filesystem_baseline, drifted  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "base_drift_parity.json"


def materialize(root: Path, tree: dict) -> None:
    for rel, spec in tree.items():
        full = root / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(spec, dict) and "dir" in spec:
            full.mkdir(parents=True, exist_ok=True)
        elif isinstance(spec, dict) and "symlink" in spec:
            os.symlink(spec["symlink"], full)
        else:
            full.write_text(spec, encoding="utf-8")


def apply_ops(root: Path, ops: list) -> None:
    for op in ops:
        full = root / op["path"]
        kind = op["op"]
        if kind == "write":
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(op["content"], encoding="utf-8")
        elif kind == "rm":
            if full.is_dir() and not full.is_symlink():
                shutil.rmtree(full)
            elif full.exists() or full.is_symlink():
                full.unlink()
        elif kind == "mkdir":
            full.mkdir(parents=True, exist_ok=True)
        elif kind == "symlink":
            if full.is_symlink() or full.exists():
                full.unlink()
            os.symlink(op["target"], full)
        elif kind == "chmod":
            os.chmod(full, op["mode"])
        else:
            raise AssertionError(kind)


class BaseDriftBehaviourTests(unittest.TestCase):
    def test_content_change_is_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("abc")
            before = capture_filesystem_baseline(root)
            (root / "a.txt").write_text("xyz")
            self.assertTrue(drifted(before, capture_filesystem_baseline(root)))

    def test_unchanged_tree_is_not_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("abc")
            before = capture_filesystem_baseline(root)
            self.assertFalse(drifted(before, capture_filesystem_baseline(root)))

    def test_git_directory_is_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            (root / ".git" / "HEAD").write_text("ref1")
            before = capture_filesystem_baseline(root)
            (root / ".git" / "HEAD").write_text("ref2")
            self.assertFalse(drifted(before, capture_filesystem_baseline(root)))

    def test_ignored_directory_is_observed_not_walked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "dist").mkdir()
            (root / "dist" / "bundle.js").write_text("x")
            policy = {"ignore": ["dist/"]}
            baseline = capture_filesystem_baseline(root, policy)
            self.assertTrue(baseline["partialObservation"])
            self.assertEqual(baseline["ignoredPaths"], ["dist"])
            self.assertEqual(baseline["ignoredObservations"][0]["kind"], "directory")

    def test_sorting_makes_fingerprint_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ["b.txt", "a.txt", "c.txt"]:
                (root / name).write_text(name)
            first = capture_filesystem_baseline(root)["fingerprint"]
            second = capture_filesystem_baseline(root)["fingerprint"]
            self.assertEqual(first, second)


class BaseDriftParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scenarios = json.loads(FIXTURE.read_text(encoding="utf-8"))["scenarios"]

    def test_every_recorded_decision_is_reproduced(self):
        mismatches = []
        for scenario in self.scenarios:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                materialize(root, scenario["tree"])
                policy = scenario["policy"] or {}
                before = capture_filesystem_baseline(root, policy)
                apply_ops(root, scenario["ops"])
                after = capture_filesystem_baseline(root, policy)
                got = {
                    "drift": drifted(before, after),
                    "partialObservation": after["partialObservation"],
                    "ignoredPaths": after["ignoredPaths"],
                    "ignoredStatuses": [o["status"] for o in after["ignoredObservations"]],
                }
                want = dict(scenario["expect"])
                divergence = scenario.get("divergence")
                if divergence and divergence["field"] == "drift":
                    want["drift"] = divergence["canonicalDrift"]
                if got != want:
                    mismatches.append((scenario["name"], got, want))
        self.assertEqual(mismatches, [], f"mismatches: {mismatches}")

    def test_divergence_is_declared_and_only_one(self):
        """The only intended differences from the source are the execute-bit scenarios (ADR-0003)."""
        declared = [s["name"] for s in self.scenarios if s.get("divergence")]
        self.assertEqual(sorted(declared), ["chmod-owner-exec-added", "mode-change-only"])


class ExecuteBitTests(unittest.TestCase):
    def test_adding_owner_execute_is_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "run.sh"
            script.write_text("echo")
            os.chmod(script, 0o644)
            before = capture_filesystem_baseline(root)
            os.chmod(script, 0o744)
            self.assertTrue(drifted(before, capture_filesystem_baseline(root)))

    def test_removing_owner_execute_is_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "run.sh"
            script.write_text("echo")
            os.chmod(script, 0o755)
            before = capture_filesystem_baseline(root)
            os.chmod(script, 0o644)
            self.assertTrue(drifted(before, capture_filesystem_baseline(root)))

    def test_non_execute_permission_change_is_not_drift(self):
        """Matches the Git baseline, which does not model other mode bits."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes.txt").write_text("t")
            os.chmod(root / "notes.txt", 0o644)
            before = capture_filesystem_baseline(root)
            os.chmod(root / "notes.txt", 0o600)
            self.assertFalse(drifted(before, capture_filesystem_baseline(root)))


if __name__ == "__main__":
    unittest.main()
