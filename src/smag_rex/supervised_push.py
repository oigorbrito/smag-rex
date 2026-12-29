"""Supervised push: remote push only after local governance PASS, and faithful CI status recording.

Port of the donor's ``supervised-push.mjs`` (``supervisedPush``, ``recordCIStatus``). The donor is async with a process
runner; this port is synchronous and takes the same injected runner shape: a callable taking ``command``, ``args`` and
``cwd`` and returning a mapping with ``ok``, ``stdout`` and ``stderr``. Protected branches are refused and never
pushed to. A CI failure is recorded as FAIL and never upgraded.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

PROTECTED_BRANCHES = frozenset(("main", "master", "dev", "production", "release"))

RunProcess = Callable[..., Mapping[str, Any]]
FetchChecks = Callable[[str], Any]


def supervised_push(
    *,
    local_branch: str | None = None,
    remote_name: str | None = None,
    authorized_branch: str | None = None,
    remote_path: str | None = None,
    governance: Mapping[str, Any] | None = None,
    run_process: RunProcess,
) -> dict[str, Any]:
    remote = remote_name if remote_name is not None else "origin"

    # I3: the target must not be mutated before the local gates pass.
    decision = governance.get("finalDecision") if isinstance(governance, Mapping) else None
    if decision != "PASS":
        label = decision if decision is not None else "missing"
        return _refused(f'push refused: governance result is "{label}", not PASS')

    target = authorized_branch
    if not target:
        return _refused("push refused: authorizedBranch not specified")
    if target.lower() in PROTECTED_BRANCHES:
        return {
            "ok": False,
            "reason": f'push refused: "{target}" is a protected branch. Use a work branch.',
            "pushed": False,
            "branch": target,
            "remote": remote,
            "sha": None,
        }

    sha_result = run_process(command="git", args=["rev-parse", "HEAD"], cwd=remote_path)
    sha = sha_result["stdout"].strip() if sha_result.get("ok") else None

    source = local_branch if local_branch is not None else target
    push_result = run_process(
        command="git", args=["push", remote, f"{source}:{target}"], cwd=remote_path
    )
    if not push_result.get("ok"):
        detail = push_result.get("stderr") or push_result.get("stdout") or "unknown error"
        return {
            "ok": False,
            "reason": f"git push failed: {detail}",
            "pushed": False,
            "branch": target,
            "remote": remote,
            "sha": sha,
        }

    return {"ok": True, "reason": "push succeeded", "pushed": True, "branch": target, "remote": remote, "sha": sha}


def record_ci_status(sha: str, fetch_checks: FetchChecks) -> dict[str, Any]:
    """Classify the check runs of ``sha``. Read-only: a failure is never upgraded to PASS."""
    try:
        checks = fetch_checks(sha)
    except Exception as error:  # the donor catches any error from the fetch and records it
        return {"status": "FETCH_ERROR", "sha": sha, "reason": str(error), "runs": []}

    raw_runs = checks.get("check_runs") if isinstance(checks, Mapping) else None
    runs = [_map_run(run) for run in (raw_runs or [])]

    if not runs:
        return {"status": "NO_CHECKS", "sha": sha, "runs": runs}
    if not all(r.get("status") == "completed" for r in runs):
        return {"status": "PENDING", "sha": sha, "runs": runs}
    if any(r.get("conclusion") in ("failure", "timed_out") for r in runs):
        return {"status": "FAIL", "sha": sha, "runs": runs}
    if all(r.get("conclusion") in ("success", "skipped", "neutral") for r in runs):
        return {"status": "PASS", "sha": sha, "runs": runs}
    return {"status": "MIXED", "sha": sha, "runs": runs}


def _map_run(run: Mapping[str, Any]) -> dict[str, Any]:
    # A key the source did not supply stays absent (the donor's undefined); an explicit null stays null.
    mapped: dict[str, Any] = {}
    for key, source_key in (("name", "name"), ("status", "status"), ("conclusion", "conclusion"), ("url", "html_url")):
        if source_key in run:
            mapped[key] = run[source_key]
    return mapped


def _refused(reason: str) -> dict[str, Any]:
    return {"ok": False, "reason": reason, "pushed": False, "branch": None, "remote": None, "sha": None}
