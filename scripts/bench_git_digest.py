"""Measure the cost of the content digest in the Git baseline (ADR-0004).

Builds a reproducible dirty repository, then times:
  - the source's fingerprint inputs (rev-parse, status, ls-files) alone;
  - the full canonical capture (the same plus the content digest).

Usage:  python scripts/bench_git_digest.py [--tracked N] [--untracked N] [--size-kb K] [--runs R]
Output: JSON on stdout. Nothing is written inside the repository except the temporary tree.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smag_rex import git_baseline  # noqa: E402

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "bench",
    "GIT_AUTHOR_EMAIL": "bench@bench",
    "GIT_COMMITTER_NAME": "bench",
    "GIT_COMMITTER_EMAIL": "bench@bench",
}


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=GIT_ENV)


def build_repo(root: Path, tracked: int, untracked: int, size_kb: int, seed: int) -> dict:
    rng = random.Random(seed)
    git(root, "init", "-q", "-b", "main")
    payload = {}
    for i in range(tracked):
        rel = f"src/pkg{i % 50}/file{i}.txt"
        payload[rel] = rng.randbytes(size_kb * 1024)
    for rel, data in payload.items():
        full = root / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(data)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    # Make every tracked file dirty with new content.
    for rel in payload:
        (root / rel).write_bytes(rng.randbytes(size_kb * 1024))
    # Untracked files, also dirty.
    for i in range(untracked):
        full = root / f"scratch/u{i % 20}/new{i}.txt"
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(rng.randbytes(max(1, size_kb // 4) * 1024))
    return {"tracked_dirty": len(payload), "untracked": untracked, "bytes_per_file_kb": size_kb}


def time_fn(fn, runs: int) -> dict:
    samples = []
    for _ in range(runs):
        start = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - start)
    return {
        "runs": runs,
        "median_s": round(statistics.median(samples), 4),
        "min_s": round(min(samples), 4),
        "max_s": round(max(samples), 4),
    }


def source_inputs_only(root: str) -> None:
    git_baseline._run_git_text(root, ["rev-parse", "HEAD"])
    status = git_baseline._run_git_text(root, ["status", "--porcelain=v1", "-z", "--untracked-files=all", "."])
    git_baseline._run_git_text(root, ["ls-files", "-z", "."])
    return status


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tracked", type=int, default=3000)
    parser.add_argument("--untracked", type=int, default=2000)
    parser.add_argument("--size-kb", type=int, default=64)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="bench-digest-"))
    try:
        setup = build_repo(tmp, args.tracked, args.untracked, args.size_kb, args.seed)
        status = source_inputs_only(str(tmp))
        changed_paths = len(git_baseline.status_paths(status))
        dirty_bytes = sum(
            (tmp / p).stat().st_size for p in git_baseline.status_paths(status) if (tmp / p).is_file()
        )

        base = time_fn(lambda: source_inputs_only(str(tmp)), args.runs)
        full = time_fn(lambda: git_baseline.get_git_baseline(tmp), args.runs)
        digest_only = time_fn(lambda: git_baseline.content_digest(str(tmp), status), args.runs)

        result = {
            "machine": {"python": platform.python_version(), "git": "2.43.0", "cpus": os.cpu_count(), "system": platform.system()},
            "workload": {**setup, "changed_paths": changed_paths, "dirty_bytes": dirty_bytes, "dirty_mib": round(dirty_bytes / 2**20, 1)},
            "source_inputs_only": base,
            "canonical_full_capture": full,
            "digest_only": digest_only,
            "overhead_ratio": round(full["median_s"] / base["median_s"], 2) if base["median_s"] else None,
        }
        print(json.dumps(result, indent=2))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
