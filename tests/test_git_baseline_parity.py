"""Parity tests for the Git baseline capture (ported from smag-governance/src/git.mjs).

tests/fixtures/git_baseline_parity.json was produced by running the original
getGitBaseline on real git repositories. These tests replay the same operations
with git from this machine and compare drift decisions and the unborn-repo error.
Fingerprint values are not compared, because commit hashes differ per run.
"""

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

from smagx.git_baseline import git_baseline_drifted, get_git_baseline, try_git_baseline  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "git_baseline_parity.json"
GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=GIT_ENV)


def write(root: Path, rel: str, content: str) -> None:
    full = root / rel
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8")


def make_repo(root: Path, files: dict, commit: bool = True, gitignore: str = None) -> None:
    git(root, "init", "-q", "-b", "main")
    if gitignore is not None:
        write(root, ".gitignore", gitignore)
    for rel, content in files.items():
        write(root, rel, content)
    if commit:
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "base")


def apply_op(root: Path, op: list) -> None:
    kind = op[0]
    if kind == "w":
        write(root, op[1], op[2])
    elif kind == "commit":
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", op[1])
    elif kind == "add":
        git(root, "add", op[1])
    elif kind == "chmod":
        os.chmod(root / op[1], op[2])
    elif kind == "rm":
        git(root, "rm", "-q", op[1])
    elif kind == "mv":
        git(root, "mv", op[1], op[2])
    else:
        raise AssertionError(kind)


SETUPS = {
    "clean-no-change": ({"src/a.ts": "a"}, {}),
    "tracked-edit": ({"src/a.ts": "a"}, {}),
    "untracked-added": ({"src/a.ts": "a"}, {}),
    "untracked-content-changed-while-dirty": ({"src/a.ts": "a"}, {}),
    "tracked-modified-again-while-dirty": ({"src/a.ts": "a"}, {}),
    "new-commit-head-moves": ({"src/a.ts": "a"}, {}),
    "staged-change": ({"src/a.ts": "a"}, {}),
    "exec-bit-change": ({"run.sh": "echo"}, {}),
    "tracked-deleted": ({"src/a.ts": "a", "src/b.ts": "b"}, {}),
    "gitignored-file-added": ({"src/a.ts": "a"}, {"gitignore": "dist/\n"}),
    "git-mv-rename": ({"src/a.ts": "a"}, {}),
    "unborn-repo-throws": ({"src/a.ts": "a"}, {"commit": False}),
}


class GitBaselineParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scenarios = json.loads(FIXTURE.read_text(encoding="utf-8"))["scenarios"]

    def test_every_recorded_decision_is_reproduced(self):
        mismatches = []
        for scenario in self.scenarios:
            files, options = SETUPS[scenario["name"]]
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                make_repo(root, files, commit=options.get("commit", True), gitignore=options.get("gitignore"))
                for op in scenario["pre"]:
                    apply_op(root, op)
                before, before_err = try_git_baseline(root)
                for op in scenario["ops"]:
                    apply_op(root, op)
                after, after_err = try_git_baseline(root)
                throws = before_err is not None or after_err is not None
                if throws:
                    got = {"throws": True, "drift": None, "headChanged": None}
                else:
                    got = {
                        "throws": False,
                        "drift": git_baseline_drifted(before, after),
                        "headChanged": before["head"] != after["head"],
                    }
                want = dict(scenario["expect"])
                if scenario.get("divergence") and scenario["divergence"]["field"] == "drift":
                    want["drift"] = scenario["divergence"]["canonicalDrift"]
                if got != want:
                    mismatches.append((scenario["name"], got, want))
        self.assertEqual(mismatches, [], f"mismatches: {mismatches}")

    def test_unborn_repository_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"src/a.ts": "a"}, commit=False)
            with self.assertRaises(RuntimeError):
                get_git_baseline(root)


class GitBaselineContentDigestTests(unittest.TestCase):
    def test_second_edit_to_already_dirty_path_is_drift(self):
        """ADR-0004: the source missed this case; the canonical capture detects it."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"src/a.ts": "a"})
            write(root, "src/a.ts", "first edit")
            before = get_git_baseline(root)
            write(root, "src/a.ts", "second, different edit")
            self.assertTrue(git_baseline_drifted(before, get_git_baseline(root)))

    def test_same_content_rewrite_is_not_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"src/a.ts": "a"})
            write(root, "src/a.ts", "edited")
            before = get_git_baseline(root)
            write(root, "src/a.ts", "edited")
            self.assertFalse(git_baseline_drifted(before, get_git_baseline(root)))

    def test_deleting_a_dirty_untracked_file_is_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"src/a.ts": "a"})
            write(root, "new.txt", "n")
            before = get_git_baseline(root)
            (root / "new.txt").unlink()
            self.assertTrue(git_baseline_drifted(before, get_git_baseline(root)))

    def test_rename_origin_side_is_covered(self):
        from smagx.git_baseline import status_paths

        self.assertEqual(status_paths(" M src/a.ts\0R  new.ts\0old.ts\0"), ["new.ts", "old.ts", "src/a.ts"])

    def test_head_movement_is_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(root, {"src/a.ts": "a"})
            before = get_git_baseline(root)
            write(root, "src/a.ts", "b")
            git(root, "add", "-A")
            git(root, "commit", "-q", "-m", "next")
            self.assertTrue(git_baseline_drifted(before, get_git_baseline(root)))


def _previous_content_digest(root: str, relative: str) -> str:
    """The three-check version this change replaced. Kept only to prove equivalence."""
    full = os.path.join(root, relative)
    if os.path.islink(full):
        import hashlib as _h
        return "L " + _h.sha256(os.readlink(full).encode("utf-8", errors="surrogateescape")).hexdigest()
    if os.path.isfile(full):
        import hashlib as _h, stat as _st
        executable = 1 if os.stat(full).st_mode & _st.S_IXUSR else 0
        with open(full, "rb") as handle:
            return f"F {_h.sha256(handle.read()).hexdigest()} {executable}"
    if os.path.isdir(full):
        return "D"
    return "X"


class ContentDigestEquivalenceTests(unittest.TestCase):
    def test_single_lstat_matches_previous_checks_for_every_path_kind(self):
        from smagx.git_baseline import _content_digest

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, "plain.txt", "p")
            write(root, "run.sh", "echo")
            os.chmod(root / "run.sh", 0o755)
            os.symlink("plain.txt", root / "link_ok")
            os.symlink("does-not-exist", root / "link_broken")
            (root / "nested_repo").mkdir()
            cases = ["plain.txt", "run.sh", "link_ok", "link_broken", "nested_repo", "missing.txt"]
            mismatches = [
                (c, _content_digest(str(root), c), _previous_content_digest(str(root), c))
                for c in cases
                if _content_digest(str(root), c) != _previous_content_digest(str(root), c)
            ]
            self.assertEqual(mismatches, [])


if __name__ == "__main__":
    unittest.main()
