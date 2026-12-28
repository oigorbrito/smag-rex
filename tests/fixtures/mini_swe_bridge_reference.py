#!/usr/bin/env python3
import argparse
import json
import platform
import sys
import uuid


RESTRICTED_SYSTEM_TEMPLATE = """
You are a software engineering agent running inside the SMAG governance boundary.

You do not have a general shell. Your action interface is a small set of SMAG commands.
Every action must be exactly one command. Do not use pipes, redirects, command chaining,
subshells, environment-variable expansion, or shell builtins unless explicitly listed.

Use observations from SMAG to inspect and modify only the staged workspace.
""".strip()

RESTRICTED_INSTANCE_TEMPLATE = """
Solve this task:

{{task}}

Available SMAG commands:

- smag-list <path> [depth]
  List files under a staged-workspace path.

- smag-read <path> [start_line] [end_line]
  Read a UTF-8 file or line range.

- smag-search <base64_regex> [path]
  Search staged files. The regex argument is UTF-8 encoded as standard base64.

- smag-write-b64 <path> <base64_content>
  Write a UTF-8 file. Content must be standard base64.

- smag-replace-b64 <path> <base64_old> <base64_new>
  Replace exactly one occurrence in a UTF-8 file. Old/new text must be standard base64.

- smag-submit [base64_summary]
  Finish the task. Optional summary must be UTF-8 encoded as standard base64.

Rules:

1. Use only one command per action.
2. Prefer smag-read/smag-search before editing.
3. Use smag-replace-b64 for focused edits and smag-write-b64 when replacing a complete file.
4. Paths must be relative to the staged workspace.
5. If a command is denied, adapt to the available capability surface; do not attempt to bypass it.
6. After verifying the requested change, finish with smag-submit.
""".strip()


def send(message):
    sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
    sys.stdout.flush()


class SmagRpcEnvironment:
    def __init__(self):
        self.cwd = ""
        self.timeout = 30

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict:
        request_id = uuid.uuid4().hex
        send({
            "type": "ACTION_REQUEST",
            "id": request_id,
            "action": action,
            "cwd": cwd or self.cwd,
            "timeoutMs": int((timeout or self.timeout) * 1000),
        })

        line = sys.stdin.readline()
        if not line:
            raise RuntimeError("SMAG command broker disconnected")

        response = json.loads(line)
        if response.get("type") != "ACTION_RESULT" or response.get("id") != request_id:
            raise RuntimeError("invalid SMAG action response")
        if response.get("error"):
            raise RuntimeError(response["error"])

        result = response.get("result") or {}
        raw_code = result.get("returncode")
        if raw_code is None:
            raw_code = result.get("code")
        if raw_code is None:
            raw_code = 0 if result.get("ok", True) else 1

        merged_output = result.get("output")
        if merged_output is None:
            if result.get("content") is not None:
                merged_output = str(result.get("content"))
            elif result.get("items") is not None or result.get("matches") is not None:
                merged_output = json.dumps(result, separators=(",", ":"))
            else:
                merged_output = str(result.get("stdout", ""))
                stderr = str(result.get("stderr", ""))
                if stderr:
                    merged_output += ("\n" if merged_output else "") + stderr

        output = {
            "output": str(merged_output),
            "returncode": int(raw_code),
            "exception_info": str(result.get("exception_info", result.get("error", ""))),
        }
        self._check_finished(output)
        return output

    def _raise_submitted(self, submission: str):
        from minisweagent.exceptions import Submitted

        raise Submitted({
            "role": "exit",
            "content": submission,
            "extra": {
                "exit_status": "Submitted",
                "submission": submission,
            },
        })

    def _check_finished(self, output: dict):
        lines = output.get("output", "").lstrip().splitlines(keepends=True)
        if lines and lines[0].strip() == "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" and output["returncode"] == 0:
            self._raise_submitted("".join(lines[1:]))

    def get_template_vars(self, **kwargs) -> dict:
        return {
            "cwd": self.cwd,
            "timeout": self.timeout,
            **platform.uname()._asdict(),
            **kwargs,
        }

    def serialize(self) -> dict:
        return {
            "info": {
                "config": {
                    "environment": {
                        "kind": "smag-rpc",
                        "cwd": self.cwd,
                        "timeout": self.timeout,
                    },
                    "environment_type": "smag.SmagRpcEnvironment",
                }
            }
        }


def build_agent(model_name: str, mode: str, allowed_commands: list[str], model_config_overrides: dict | None = None):
    from minisweagent.agents.default import AgentConfig, DefaultAgent
    from minisweagent.config import builtin_config_dir, get_config_from_spec
    from minisweagent.models import get_model

    config = get_config_from_spec(str(builtin_config_dir / "mini.yaml"))
    model_config = dict(config.get("model", {}))
    overrides = model_config_overrides if isinstance(model_config_overrides, dict) else {}
    for key, value in overrides.items():
        if key == "model_name":
            continue
        if key == "model_kwargs" and isinstance(value, dict):
            merged_kwargs = dict(model_config.get("model_kwargs", {}))
            merged_kwargs.update(value)
            model_config["model_kwargs"] = merged_kwargs
        else:
            model_config[key] = value
    model_config["model_name"] = model_name

    agent_config = dict(config.get("agent", {}))
    allowed = set(AgentConfig.model_fields)
    agent_config = {key: value for key, value in agent_config.items() if key in allowed}
    agent_config["output_path"] = None

    if mode == "restricted":
        optional = ", ".join(sorted(set(allowed_commands))) or "(none)"
        agent_config["system_template"] = RESTRICTED_SYSTEM_TEMPLATE
        agent_config["instance_template"] = (
            RESTRICTED_INSTANCE_TEMPLATE
            + "\n\nOptional allowlisted simple executables: "
            + optional
            + ". These commands are executed without a shell and may still be denied by SMAG."
        )

    class SmagAgent(DefaultAgent):
        def query(self):
            send({"type": "EVENT", "event": {"type": "MINI_SWE_MODEL_REQUEST"}})
            message = super().query()
            send({"type": "EVENT", "event": {"type": "MINI_SWE_MODEL_RESPONSE"}})
            return message

    return SmagAgent(
        get_model(config=model_config),
        SmagRpcEnvironment(),
        **agent_config,
    )


def map_status(exit_status: str) -> str:
    if exit_status == "Submitted":
        return "PASS"
    if exit_status in {"TimeExceeded", "TimeoutError"}:
        return "TIMEOUT"
    if exit_status in {"UserInterruption", "Cancelled"}:
        return "CANCELLED"
    return "FAILED"


def render_harness_task(task: str, harness: dict | None, mode: str) -> str:
    if mode != "restricted" or not isinstance(harness, dict):
        return task

    lines = [task, "", "SMAG harness strategy: " + str(harness.get("strategy", "unknown"))]

    phases = harness.get("phases")
    if isinstance(phases, list) and phases:
        lines.append("")
        lines.append("Required engineering phases:")
        for phase in phases:
            if not isinstance(phase, dict):
                continue
            phase_id = str(phase.get("id", "phase"))
            objective = str(phase.get("objective", ""))
            lines.append(f"- {phase_id}: {objective}")

    repository = harness.get("repository")
    if isinstance(repository, dict):
        rendered = repository.get("rendered")
        if isinstance(rendered, str) and rendered.strip():
            lines.append("")
            lines.append("Repository structural map (budgeted, not complete):")
            lines.append(rendered)

    constraints = harness.get("constraints")
    if isinstance(constraints, dict):
        allowed = constraints.get("allowedPaths")
        denied = constraints.get("deniedPaths")
        lines.append("")
        lines.append("Governance constraints:")
        lines.append("- Allowed path patterns: " + json.dumps(allowed if isinstance(allowed, list) else []))
        lines.append("- Denied path patterns: " + json.dumps(denied if isinstance(denied, list) else []))
        lines.append("- You cannot approve or promote changes; SMAG owns acceptance and promotion.")

    lines.append("")
    lines.append("Trajectory rule: observe the repository with smag-list, smag-read, or smag-search before the first mutation.")
    lines.append("After editing, re-observe the changed area before smag-submit.")
    return "\n".join(lines)


def run_task(model_name: str, task: str, session_id: str, mode: str, allowed_commands: list[str], harness: dict | None, model_config: dict):
    agent = build_agent(model_name, mode, allowed_commands, model_config)
    result = agent.run(render_harness_task(task, harness, mode))
    serialized = agent.serialize()

    stats = serialized.get("info", {}).get("model_stats", {})
    send({
        "type": "RESULT",
        "status": map_status(result.get("exit_status", "")),
        "exitStatus": result.get("exit_status", ""),
        "submission": result.get("submission", ""),
        "sessionId": session_id,
        "usage": {
            "apiCalls": stats.get("api_calls"),
        },
        "cost": "UNKNOWN_COST",
    })


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--mode", choices=["restricted", "isolated"], default="restricted")
    parser.add_argument("--allowed-command", action="append", default=[])
    parser.add_argument("--model-config-json", default="{}")
    args = parser.parse_args()

    try:
        model_config = json.loads(args.model_config_json)
        if not isinstance(model_config, dict):
            raise ValueError("model config must be a JSON object")
    except Exception as error:
        send({"type": "BRIDGE_ERROR", "error": f"invalid model config: {error}"})
        return 4

    try:
        import minisweagent
    except Exception as error:
        send({"type": "BRIDGE_ERROR", "error": f"mini-swe-agent unavailable: {error}"})
        return 2

    try:
        build_agent(args.model, args.mode, args.allowed_command, model_config)
    except Exception as error:
        send({
            "type": "BRIDGE_ERROR",
            "error": f"mini-swe model/agent readiness failed: {type(error).__name__}: {error}",
        })
        return 3

    send({
        "type": "READY",
        "version": getattr(minisweagent, "__version__", None),
        "model": args.model,
        "mode": args.mode,
        "allowedCommands": sorted(set(args.allowed_command)),
    })

    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
            if message.get("type") != "RUN":
                send({"type": "RUN_ERROR", "error": "expected RUN message"})
                continue

            run_task(
                args.model,
                str(message.get("task", "")),
                str(message.get("sessionId", "")),
                args.mode,
                args.allowed_command,
                message.get("harness") if isinstance(message.get("harness"), dict) else None,
                model_config,
            )
        except Exception as error:
            send({
                "type": "RUN_ERROR",
                "error": f"{type(error).__name__}: {error}",
            })

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
