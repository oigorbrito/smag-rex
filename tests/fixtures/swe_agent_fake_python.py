"""Stands in for the SWE-agent Python entry point. Behaviour chosen by SWEFAKE_MODE; invocations logged."""
import json, os, re, sys, time
from pathlib import Path

log = os.environ.get("SWEFAKE_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("run\n")

mode = os.environ.get("SWEFAKE_MODE", "submit")
code = sys.argv[2] if len(sys.argv) > 2 else ""
match = re.search(r'Path\((".*?")\)', code)
config = json.loads(Path(json.loads(match.group(1))).read_text(encoding="utf-8")) if match else {}
output_dir = Path(config.get("output_dir", "."))

capture = os.environ.get("SWEFAKE_CAPTURE")
if capture and config:
    sandbox = str(output_dir.parent)
    bundle = Path(config["agent"]["tools"]["bundles"][0]["path"])
    files = {str(f.relative_to(bundle)): f.read_text(encoding="utf-8") for f in sorted(bundle.rglob("*")) if f.is_file()}
    scrubbed = json.loads(json.dumps(config, indent=2).replace(sandbox, "<SANDBOX>"))
    Path(capture).write_text(json.dumps({"config": scrubbed, "bundleFiles": {k: v.replace(sandbox, "<SANDBOX>") for k, v in files.items()}}, indent=1, sort_keys=True), encoding="utf-8")

if mode == "exit2":
    sys.stderr.write("boom\n")
    sys.exit(2)
if mode == "sleep":
    time.sleep(1.5)
if mode == "no-traj":
    sys.exit(0)
run_dir = output_dir / "run"
run_dir.mkdir(parents=True, exist_ok=True)
traj = {
    "info": {"exit_status": "submitted", "submission": "diff --git a/x b/x\n", "model_stats": {"instance_cost": 0}},
    "history": [
        {"tool_calls": [{"function": {"name": "smag_view"}}]},
        {"tool_calls": [{"function": {"name": "submit"}}]},
    ],
    "trajectory": [{"action": "smag_view /smag-governed-repo/a.txt"}, {"action": "submit"}],
}
if mode == "submit-patch":
    # Used by the adapter binding test: a valid observe-mutate-reobserve-submit run whose patch comes from the caller.
    traj = {
        "info": {"exit_status": "submitted", "submission": os.environ["SWEFAKE_PATCH"], "model_stats": {"instance_cost": 0}},
        "history": [
            {"tool_calls": [{"function": {"name": "smag_view"}}]},
            {"tool_calls": [{"function": {"name": "smag_replace"}}]},
            {"tool_calls": [{"function": {"name": "smag_view"}}]},
            {"tool_calls": [{"function": {"name": "submit"}}]},
        ],
        "trajectory": [{"action": "smag_view /smag-governed-repo/a.txt"}, {"action": "smag_replace /smag-governed-repo/a.txt"},
                       {"action": "smag_view /smag-governed-repo/a.txt"}, {"action": "submit"}],
    }
(run_dir / "x.traj").write_text(json.dumps(traj), encoding="utf-8")
