"""SWE-agent bridge, ported from smag-governance/src/swe-agent-process-bridge.mjs.

The bridge (1) reports readiness from `docker info` and `ollama list`, and (2) runs one SWE-agent task inside a
donor git repository built from a governed workspace snapshot, with a bundle of governed tools, and maps the
trajectory to a result.

Port notes:
- The source uses spawnSync, which blocks the event loop: cancel() cannot stop a running entry point, and an
  already-aborted signal still runs it. The port starts the entry point without blocking, polls for cancel and
  timeout, and kills the process group on stop. Declared divergence, ADR-0008 (decision 2 and 3).
- Readiness model check: the source matches the model name by substring, so `llama3` matches `llama3.1:8b`.
  The port matches the installed name exactly (with the implicit `:latest` tag). Declared divergence, ADR-0008.
- Trajectory files are searched in sorted order; the source uses directory order. Same result when one file exists.
- Not verified: a real SWE-agent run (needs SWE-agent sources, Docker and Ollama). The configuration and the bundle
  are compared with the original bridge's output; the agent itself is replaced by a stand-in entry point.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import signal as _signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Optional

from .swe_agent_runtime_spec import SWE_AGENT_PINNED_VERSION, SWE_AGENT_SOURCE_ROOT, resolve_swe_agent_python  # ADR-0037, ADR-0039
FIXTURE_TRAJECTORY_DIR = (
    "tests/test_data/trajectories/"
    "gpt4__swe-agent-test-repo__default_from_url__t-0.00__p-0.95__c-3.00__install-1"
)
FIXTURE_TRAJECTORY_NAME = "6e44b9__sweagenttestrepo-1c2844.traj"


def default_spawn_sync(command: str, args: list, *, cwd: Optional[str] = None, env: Optional[dict] = None, timeout: Optional[float] = None) -> dict:
    """Same shape as Node's spawnSync result: status, stdout, stderr, error (with code when relevant)."""
    try:
        completed = subprocess.run(
            [command, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, check=False,
        )
        return {"status": completed.returncode, "stdout": completed.stdout, "stderr": completed.stderr, "error": None, "code": None}
    except FileNotFoundError:
        return {"status": None, "stdout": "", "stderr": "", "error": f"spawnSync {command} ENOENT", "code": "ENOENT"}
    except subprocess.TimeoutExpired:
        return {"status": None, "stdout": "", "stderr": "", "error": "spawnSync ETIMEDOUT", "code": "ETIMEDOUT"}


GRACE_SECONDS = 0.25
POLL_SECONDS = 0.02


def run_entry_point(command: str, args: list, *, cwd: Optional[str], env: Optional[dict], timeout: float, is_stopped: Callable[[], bool]) -> dict:
    """Start the entry point without blocking the caller; stop it when `is_stopped()` turns true or on timeout.

    Output goes to temporary files, not pipes, so a large trajectory cannot block the child.
    Returns the spawn-result shape plus `stopped` (True when the caller stopped the run).
    """
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen([command, *args], cwd=cwd, env=env, stdout=out, stderr=err, stdin=subprocess.DEVNULL, start_new_session=True)
        deadline = time.monotonic() + timeout
        stopped = False
        timed_out = False
        while proc.poll() is None:
            if is_stopped():
                stopped = True
                break
            if time.monotonic() >= deadline:
                timed_out = True
                break
            time.sleep(POLL_SECONDS)
        if proc.poll() is None:
            _kill_group(proc)
        out.seek(0)
        err.seek(0)
        stdout = out.read().decode("utf-8", "replace")
        stderr = err.read().decode("utf-8", "replace")
    return {
        "status": proc.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "error": "spawnSync entry point ETIMEDOUT" if timed_out else None,
        "code": "ETIMEDOUT" if timed_out else None,
        "stopped": stopped,
    }


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, _signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, _signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


class SweAgentHost:
    def __init__(
        self,
        *,
        model: Optional[str] = None,
        python: Optional[str] = None,
        version: str = SWE_AGENT_PINNED_VERSION,
        source_root: Optional[str] = None,
        api_base: Optional[str] = None,
        call_limit: int = 10,
        execution_timeout_seconds: int = 30,
        total_execution_timeout_seconds: int = 180,
        process_timeout_ms: int = 240000,
        spawn: Callable[..., dict] = default_spawn_sync,
        run: Callable[..., dict] = run_entry_point,
        env: Optional[dict] = None,
    ) -> None:
        self._model = _normalize_model(model)
        if not self._model:
            raise TypeError("SWE-agent process bridge requires model")
        # Defaults follow the donor's createSweAgentProcessBridge (ADR-0039): the Python from the runtime specification,
        # the source root from the managed runtime, the API base from SMAG_SWE_AGENT_OLLAMA_URL.
        self._python = python if python is not None else resolve_swe_agent_python()
        self._version = version
        self._source_root = str(source_root) if source_root is not None else str(SWE_AGENT_SOURCE_ROOT)
        if api_base is None:
            api_base = os.environ.get("SMAG_SWE_AGENT_OLLAMA_URL")
        self._api_base = api_base if api_base is not None else "http://127.0.0.1:11434"
        self._call_limit = call_limit
        self._exec_timeout = execution_timeout_seconds
        self._total_exec_timeout = total_execution_timeout_seconds
        self._process_timeout_ms = process_timeout_ms
        self._spawn = spawn
        self._run = run
        self._env = dict(os.environ) if env is None else dict(env)
        self._active: Optional[dict] = None

    # ---- readiness ----

    def readiness(self) -> dict:
        docker = self._spawn("docker", ["info", "--format", "{{json .ServerVersion}}"], timeout=15)
        if docker.get("error") or docker.get("status") != 0:
            return {"status": "BLOCKED", "reason": _first_defined(
                docker.get("error"), _trim(docker.get("stderr")), _trim(docker.get("stdout")), "Docker daemon unavailable")}

        ollama = self._spawn("ollama", ["list"], timeout=15)
        if ollama.get("error") or ollama.get("status") != 0:
            return {"status": "BLOCKED", "reason": _first_defined(
                ollama.get("error"), _trim(ollama.get("stderr")), "Ollama unavailable")}

        bare = re.sub(r"^ollama/", "", self._model)
        if not _model_installed(ollama.get("stdout") or "", bare):
            return {"status": "BLOCKED", "reason": "required model not installed: " + bare}
        return {"status": "READY", "version": self._version, "model": self._model}

    # ---- execution ----

    def execute(self, *, task: Any, workspace_snapshot: Any, signal: Any = None) -> dict:
        files = workspace_snapshot.get("files") if isinstance(workspace_snapshot, dict) else None
        if not isinstance(files, list) or len(files) == 0:
            raise ValueError("SWE-agent bridge requires a non-empty workspace snapshot")

        # Fixed (ADR-0008): an already-aborted signal never starts the entry point.
        if _aborted(signal):
            return {"exitStatus": "cancelled"}

        sandbox = Path(tempfile.mkdtemp(prefix="smag-swe-agent-donor-"))
        self._active = {"cancelled": False}
        try:
            donor_root = sandbox / "smag-governed-repo"
            donor_root.mkdir(parents=True, exist_ok=True)
            allowed_runtime_paths = []
            for file in files:
                rel = str(file["path"])
                target = donor_root.joinpath(*rel.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(file["content"], encoding="utf-8")
                allowed_runtime_paths.append("/smag-governed-repo/" + rel.replace("\\", "/"))

            self._git(donor_root, ["init"])
            self._git(donor_root, ["config", "user.name", "SWE-agent donor"])
            self._git(donor_root, ["config", "user.email", "swe-agent-donor@example.invalid"])
            self._git(donor_root, ["add", "."])
            self._git(donor_root, ["commit", "-m", "snapshot"])

            bundle_root = _create_bundle(sandbox)
            fixture_path = Path(self._source_root) / FIXTURE_TRAJECTORY_DIR / FIXTURE_TRAJECTORY_NAME
            fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
            config = copy.deepcopy(fixture["replay_config"])
            config["env"]["repo"] = {"path": str(donor_root), "base_commit": "HEAD", "type": "local"}
            config["env"]["deployment"] = {
                "image": "python:3.11", "port": None, "docker_args": [], "startup_timeout": 180,
                "pull": "missing", "remove_images": False, "type": "docker",
            }
            config["problem_statement"] = {
                "type": "text",
                "text": " ".join([
                    "" if task is None else str(task),
                    "The repository root inside the runtime is exactly /smag-governed-repo.",
                    "The governed snapshot contains only these allowed runtime files: " + ", ".join(allowed_runtime_paths) + ".",
                    "Use smag_list/smag_search/smag_view to observe as needed.",
                    "For every changed file, observe it before mutation and re-observe it after mutation.",
                    "Do not submit immediately after a mutation. Post-change smag_view is mandatory.",
                    "Mutate only files present in the governed snapshot.",
                ]),
                "extra_fields": {},
            }
            config["output_dir"] = str(sandbox / "output")
            config["agent"]["templates"] = {
                **config["agent"].get("templates", {}),
                "system_template": " ".join([
                    "You are a bounded coding agent.",
                    "Use only the provided tools and the governed repository snapshot.",
                    "Observe before mutation.",
                    "After mutation, re-observe the changed file before submit.",
                    "Never modify a path outside the governed snapshot.",
                ]),
                "instance_template": "Task: {{problem_statement}}",
                "next_step_template": "OBSERVATION:\n{{observation}}",
                "next_step_no_output_template": "The tool completed successfully with no output.",
            }
            original_tools = config["agent"]["tools"]
            config["agent"]["tools"] = {
                **original_tools,
                "bundles": [{"path": str(bundle_root), "hidden_tools": []}],
                "env_variables": {},
                "registry_variables": {},
                "submit_command": "submit",
                "enable_bash_tool": False,
                "execution_timeout": self._exec_timeout,
                "install_timeout": 180,
                "total_execution_timeout": self._total_exec_timeout,
                "max_consecutive_execution_timeouts": 2,
                "parse_function": {**original_tools["parse_function"], "type": "function_calling"},
            }
            config["agent"]["history_processors"] = []
            config["agent"]["model"] = {
                "name": self._model,
                "api_base": self._api_base,
                "per_instance_cost_limit": 0,
                "total_cost_limit": 0,
                "per_instance_call_limit": self._call_limit,
                "temperature": 0,
                "top_p": 1,
                "max_input_tokens": 32768,
                "max_output_tokens": 2048,
                "completion_kwargs": {"timeout": 90},
                "retry": {"retries": 1, "min_wait": 1, "max_wait": 2},
            }

            Path(config["output_dir"]).mkdir(parents=True, exist_ok=True)
            config_path = sandbox / "run-config.json"
            config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
            code = "\n".join([
                "import json",
                "from pathlib import Path",
                "from sweagent.run.run_single import RunSingleConfig, run_from_config",
                "cfg = RunSingleConfig.model_validate(json.loads(Path(" + json.dumps(str(config_path)) + ").read_text()))",
                "run_from_config(cfg)",
            ])

            run_env = {**self._env, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
            # Fixed (ADR-0008): cancel() and abort now stop the running entry point instead of waiting for it.
            run = self._run(
                self._python, ["-c", code],
                cwd=self._source_root, env=run_env, timeout=self._process_timeout_ms / 1000,
                is_stopped=lambda: _aborted(signal) or self._active.get("cancelled", False),
            )
            if run.get("stopped") or _aborted(signal) or self._active.get("cancelled"):
                return {"exitStatus": "cancelled"}
            if run.get("code") == "ETIMEDOUT":
                return {"exitStatus": "timeout"}
            if run.get("status") != 0:
                return {"exitStatus": "exit_error", "error": _tail(run.get("stderr")) or _tail(run.get("stdout")) or "SWE-agent failed"}

            traj_files = _find_files(Path(config["output_dir"]), ".traj")
            if not traj_files:
                return {"exitStatus": "exit_error", "error": "SWE-agent produced no trajectory"}
            trajectory_file = traj_files[0]
            trajectory = json.loads(trajectory_file.read_text(encoding="utf-8"))
            info = trajectory.get("info") or {}
            history = trajectory.get("history") if isinstance(trajectory.get("history"), list) else []
            tool_calls = [
                call["function"]["name"]
                for item in history
                for call in (item.get("tool_calls") or [] if isinstance(item, dict) else [])
                if isinstance(call, dict) and isinstance(call.get("function"), dict) and call["function"].get("name")
            ]
            actions = trajectory.get("trajectory") if isinstance(trajectory.get("trajectory"), list) else []
            return {
                "exitStatus": info.get("exit_status") or "exit_error",
                "patch": info.get("submission") if info.get("submission") is not None else "",
                "toolCalls": tool_calls,
                "trajectory": {"file": trajectory_file.name, "actions": actions},
                "usage": info.get("model_stats"),
                "cost": 0,
            }
        finally:
            self._active = None
            shutil.rmtree(sandbox, ignore_errors=True)

    def cancel(self) -> None:
        if self._active is not None:
            self._active["cancelled"] = True

    # ---- internals ----

    def _git(self, cwd: Path, args: list) -> None:
        result = self._spawn("git", args, cwd=str(cwd))
        if result.get("error") or result.get("status") != 0:
            raise RuntimeError(result.get("error") or result.get("stderr") or result.get("stdout") or "git command failed")


def _normalize_model(value: Any) -> Optional[str]:
    if value is None:
        value = os.environ.get("SMAG_SWE_AGENT_MODEL")
    if not isinstance(value, str) or not value.strip():
        return None
    trimmed = value.strip()
    return trimmed if trimmed.startswith("ollama/") else "ollama/" + trimmed


def _model_installed(listing: str, bare: str) -> bool:
    """Exact name match on the first column of `ollama list`, with the implicit :latest tag."""
    names = set()
    for line in listing.splitlines()[1:]:
        cells = line.split()
        if cells:
            names.add(cells[0])
    return bare in names or (bare + ":latest") in names


def _first_defined(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _trim(value: Optional[str]) -> Optional[str]:
    return value.strip() if isinstance(value, str) else None


def _tail(value: Optional[str]) -> str:
    return value[-5000:] if isinstance(value, str) else ""


def _aborted(signal: Any) -> bool:
    return bool(signal is not None and getattr(signal, "aborted", False))


def _find_files(root: Path, suffix: str) -> list:
    found = []
    if not root.exists():
        return found
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if name.endswith(suffix):
                found.append(Path(dirpath) / name)
    return sorted(found)


def _create_bundle(sandbox: Path) -> Path:
    root = sandbox / "smag_aci"
    bin_dir = root / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for rel, text in BUNDLE_FILES.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


BUNDLE_FILES = {
    "config.yaml": "\n".join([
        "tools:",
        "  smag_list:",
        "    signature: \"smag_list <path>\"",
        "    docstring: \"List files recursively under a governed runtime directory.\"",
        "    arguments:",
        "      - name: path",
        "        type: string",
        "        description: \"Absolute runtime directory path.\"",
        "        required: true",
        "  smag_search:",
        "    signature: \"smag_search <text> <path>\"",
        "    docstring: \"Search governed UTF-8 files for literal text.\"",
        "    arguments:",
        "      - name: text",
        "        type: string",
        "        description: \"Literal text.\"",
        "        required: true",
        "      - name: path",
        "        type: string",
        "        description: \"Absolute runtime directory path.\"",
        "        required: true",
        "  smag_view:",
        "    signature: \"smag_view <path>\"",
        "    docstring: \"Read one governed file before and after mutation.\"",
        "    arguments:",
        "      - name: path",
        "        type: string",
        "        description: \"Absolute runtime path.\"",
        "        required: true",
        "  smag_replace:",
        "    signature: \"smag_replace <path> <old_str> <new_str>\"",
        "    docstring: \"Replace exactly one exact string.\"",
        "    arguments:",
        "      - name: path",
        "        type: string",
        "        description: \"Absolute runtime path.\"",
        "        required: true",
        "      - name: old_str",
        "        type: string",
        "        description: \"Exact old string.\"",
        "        required: true",
        "      - name: new_str",
        "        type: string",
        "        description: \"Exact new string.\"",
        "        required: true",
        "  submit:",
        "    signature: \"submit\"",
        "    docstring: \"Submit only after post-mutation smag_view verification.\"",
        "    arguments: []",
    ]) + "\n",
    "install.sh": "\n".join([
        "#!/usr/bin/env bash",
        "set -eu",
        "bundle_dir=$(pwd)",
        "for tool in \"$bundle_dir\"/bin/*; do ln -sf \"$tool\" \"/usr/local/bin/$(basename \"$tool\")\"; done",
    ]) + "\n",
    "bin/smag_list": "\n".join([
        "#!/usr/bin/env python3",
        "import pathlib, sys",
        "root = pathlib.Path(sys.argv[1])",
        "for p in sorted(root.rglob('*')):",
        "    if p.is_file(): print(p)",
    ]) + "\n",
    "bin/smag_search": "\n".join([
        "#!/usr/bin/env python3",
        "import pathlib, sys",
        "needle, root = sys.argv[1], pathlib.Path(sys.argv[2])",
        "for p in sorted(root.rglob('*')):",
        "    if not p.is_file(): continue",
        "    try: text = p.read_text(encoding='utf-8')",
        "    except Exception: continue",
        "    if needle in text: print(p)",
    ]) + "\n",
    "bin/smag_view": "\n".join([
        "#!/usr/bin/env python3",
        "import pathlib, sys",
        "print(pathlib.Path(sys.argv[1]).read_text(encoding='utf-8'), end='')",
    ]) + "\n",
    "bin/smag_replace": "\n".join([
        "#!/usr/bin/env python3",
        "import pathlib, sys",
        "p = pathlib.Path(sys.argv[1])",
        "old, new = sys.argv[2], sys.argv[3]",
        "text = p.read_text(encoding='utf-8')",
        "count = text.count(old)",
        "if count != 1: raise SystemExit(f'expected exactly one match, found {count}')",
        "p.write_text(text.replace(old, new, 1), encoding='utf-8')",
        "print('SMAG_REPLACE_OK')",
    ]) + "\n",
    "bin/submit": "\n".join([
        "#!/usr/bin/env bash",
        "set -eu",
        "git add -A",
        "git diff --cached > /root/model.patch",
        "echo '<<SWE_AGENT_SUBMISSION>>'",
        "cat /root/model.patch",
        "echo '<<SWE_AGENT_SUBMISSION>>'",
    ]) + "\n",
}
