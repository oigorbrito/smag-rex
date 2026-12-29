"""Parity replay of smag-governance/src/git.mjs against real git 2.43 repositories.

Fixtures: tests/fixtures/git_workspace_scenarios_parity.json (recorded by
tests/fixtures/git_generators/gen-git.mjs running the source on temporary repositories) and
tests/fixtures/git_workspace_pure_parity.json (parsePorcelainStatusZ, buildLocalCloneArgs, summarizeChanges).
Each scenario rebuilds the same workspace, runs the same actions, and compares results and final trees.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from smag_rex import git_workspace as G  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
ID_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z",
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _sub(value, ctx):
    if isinstance(value, str):
        return value.replace("<SRC>", ctx["SRC"]).replace("<DST>", ctx["DST"]).replace("<ROOT>", ctx["ROOT"])
    if isinstance(value, list):
        return [_sub(v, ctx) for v in value]
    if isinstance(value, dict):
        return {k: _sub(v, ctx) for k, v in value.items()}
    return value


def _sh(cwd, args, env_home):
    env = {**os.environ, **ID_ENV, "HOME": env_home}
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=False)


def _apply(steps, root, home):
    for s in steps:
        p = os.path.join(root, s.get("path", ""))
        op = s["op"]
        if op == "write":
            os.makedirs(os.path.dirname(p), exist_ok=True)
            Path(p).write_text(s["content"], encoding="utf-8")
        elif op == "mkdir":
            os.makedirs(p, exist_ok=True)
        elif op == "delete":
            if os.path.islink(p) or os.path.isfile(p):
                os.unlink(p)
            elif os.path.isdir(p):
                shutil.rmtree(p)
        elif op == "symlink":
            os.makedirs(os.path.dirname(p), exist_ok=True)
            os.symlink(s["target"], p)
        elif op == "chmod":
            os.chmod(p, s["mode"])
        elif op == "git":
            _must(_sh(root, s["args"], home))
        elif op == "commit":
            if not os.path.exists(os.path.join(root, ".git")):
                _must(_sh(root, ["init", "-q"], home))
            _must(_sh(root, ["add", "-A"], home))
            _must(_sh(root, ["commit", "-q", "-m", s.get("message", "init"), "--allow-empty"], home))
        else:
            raise AssertionError("unknown step " + op)


def _must(result):
    if result.returncode != 0:
        raise AssertionError(result.stderr)


def _snapshot(root):
    out: dict = {}

    def walk(directory, rel):
        for name in sorted(os.listdir(directory)):
            if rel == "" and name == ".git":
                out[".git"] = "dir"
                continue
            full = os.path.join(directory, name)
            r = rel + "/" + name if rel else name
            info = os.lstat(full)
            if stat.S_ISLNK(info.st_mode):
                out[r] = "link:" + os.readlink(full)
            elif stat.S_ISDIR(info.st_mode):
                out[r] = "dir"
                walk(full, r)
            else:
                digest = hashlib.sha256(Path(full).read_bytes()).hexdigest()
                out[r] = "file:" + digest + ":" + ("x" if info.st_mode & 0o111 else "-")

    if os.path.exists(root):
        walk(root, "")
    return out


async def _call(fn, args):
    if fn == "copyWorkspaceTree":
        return G.copy_workspace_tree(args[0], args[1], platform=args[2]["platform"])
    if fn == "backupDirectory":
        return await G.backup_directory(args[0], args[1])
    if fn == "listChangedFiles":
        return await G.list_changed_files(args[0])
    if fn == "isGitRepo":
        return await G.is_git_repo(args[0])
    if fn == "restoreDirectory":
        return G.restore_directory(args[0], args[1])
    if fn == "applyPromotion":
        return G.apply_promotion(args[0], args[1], args[2])
    raise AssertionError(fn)


class GitWorkspaceScenarioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = json.loads((FIX / "git_workspace_scenarios_parity.json").read_text())["rows"]
        cls.tmp = tempfile.mkdtemp(prefix="git-parity-")
        cls.scenarios = json.loads((FIX.parent / "fixtures" / "git_generators" / "scenarios.json").read_text())

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_every_recorded_scenario_replays_identically(self):
        by_id = {r["id"]: r for r in self.rows}
        for sc in self.scenarios:
            if sc.get("kind") != "scenario":
                continue
            with self.subTest(scenario=sc["id"]):
                expected = by_id[sc["id"]]
                root = os.path.join(self.tmp, sc["id"])
                ctx = {"ROOT": root, "SRC": os.path.join(root, "src"), "DST": os.path.join(root, "dst")}
                if sc.get("dstOverride"):
                    ctx["DST"] = _sub(sc["dstOverride"], ctx)
                os.makedirs(ctx["SRC"], exist_ok=True)
                home = root
                _apply(_sub(sc.get("setup", []), ctx), ctx["SRC"], home)
                if sc.get("prepare"):
                    os.makedirs(ctx["DST"], exist_ok=True)
                    _apply(_sub(sc["prepare"].get("target", []), ctx), ctx["DST"], home)
                    _apply(_sub(sc["prepare"].get("staging", []), ctx), ctx["SRC"], home)
                actual = []
                for a in sc["actions"]:
                    if "step" in a:
                        _apply([_sub(a["step"], ctx)], ctx["DST"] if a.get("in") == "dst" else ctx["SRC"], home)
                        actual.append({"step": True})
                        continue
                    if "out" in a:
                        r = _sh(_sub(a["cwd"], ctx), _sub(a["args"], ctx), home)
                        actual.append({"out": r.stdout.strip() if r.returncode == 0 else "", "code": r.returncode})
                        continue
                    try:
                        value = asyncio.run(_call(a["fn"], _sub(a["args"], ctx)))
                        actual.append({"value": value if value is not None else None})
                    except Exception as e:  # noqa: BLE001 - recorded as data, like the generator
                        actual.append({"error": str(e).split("\n")[0].strip()})
                self.assertEqual(actual, _normalise(expected["results"]))
                self.assertEqual(_snapshot(ctx["SRC"]), expected["src"])
                self.assertEqual(_snapshot(ctx["DST"]), expected["dst"])


def _normalise(results):
    out = []
    for r in results:
        if "error" in r:
            out.append({"error": r["error"]})
        elif "value" in r:
            out.append({"value": r["value"]})
        else:
            out.append(r)
    return out


class GitWorkspacePureTests(unittest.TestCase):
    def test_pure_helpers_match_source(self):
        rows = json.loads((FIX / "git_workspace_pure_parity.json").read_text())["rows"]
        for row in rows:
            with self.subTest(row=row["id"]):
                kind = row["kind"]
                if kind == "parse":
                    got = {"value": G.parse_porcelain_status_z(row["input"])}
                elif kind == "cloneArgs":
                    got = {"value": G.build_local_clone_args(*row["input"])}
                elif kind == "summarize":
                    got = {"value": G.summarize_changes(row["input"])}
                else:
                    raise AssertionError(kind)
                self.assertEqual(got, row["outcome"])


if __name__ == "__main__":
    unittest.main()
