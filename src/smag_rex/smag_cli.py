"""SMAG command line: argument parsing, the run path, agents, and the dispatcher (donor smag-core.mjs ``main``).

Ported here: ``parseArgs``, ``printUsage``, the dispatcher, ``agents``, ``run`` (text or task file), and the task path
(``runTask``) with its printers and the no-READY selection. Not ported (answered with exit 70 and a message, never
silently): ``init``, ``doctor``, ``reproduce``, ``issue``, ``pr``, ``github``, ``mission`` and ``--version``. Their
donor modules are not ported yet (see ADR-0042).

Output is written to the ``out`` and ``err`` writers given to ``main``. Exit codes are returned, not set on a process.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import stat
import sys
import time
from typing import Any, Callable, Mapping, Optional

from .config import load_config
from .js_undefined import UNDEFINED
from .executor_discovery import discover_executors, select_executor
from .mini_swe_command_broker import js_truthy
from .retry_budget import build_budget_gate, run_with_retry
from .smag_core import (
    EXIT_CODES,
    build_executor_runtime,
    build_operational_executor_adapter,
    exit_code_for,
    resolve_operational_executor_selection,
)
from .startup_readiness import create_executor_readiness_probe
from .supervisor_session import create_supervisor_session

NOT_PORTED_SUBCOMMANDS = ("init", "doctor", "reproduce", "issue", "pr", "github", "mission")
SUBCOMMANDS = ("agents", "init", "doctor", "run", "reproduce", "issue", "pr", "github", "mission")
VALUE_FLAGS = {
    "agent", "executor", "profile", "repo", "retry", "repeat", "output", "max-turns", "max-cost", "issues", "id",
    "max-work-units", "action", "approver", "kind", "expires", "diff-hash",
}
_NO_DECISION_RESULT = {"finalDecision": "INTERNAL_FAILURE", "reason": "no result"}
_INT_PREFIX = re.compile(r"\s*[+-]?\d+")
_FLOAT_PREFIX = re.compile(r"\s*([+-]?(?:Infinity|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?))")


def js_json(value: Any, indent: Optional[int] = None) -> str:
    """JSON.stringify(value, null, indent) for the donor's output: undefined fields are dropped, undefined array items
    and NaN/Infinity become null, and key order is kept."""
    return json.dumps(_js_plain(value), indent=indent, ensure_ascii=False)


def _js_plain(value: Any) -> Any:
    if value is UNDEFINED:
        return _DROP
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            plain = _js_plain(item)
            if plain is not _DROP:
                out[key] = plain
        return out
    if isinstance(value, (list, tuple)):
        return [None if _js_plain(item) is _DROP else _js_plain(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


_DROP = object()


def _nullish(value: Any, default: Any) -> Any:
    return default if value is None else value


def _js_string(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if value.is_integer():
            return str(int(value))
    return str(value)


def js_parse_int(value: Any) -> float:
    """JavaScript parseInt(value, 10): leading whitespace and sign, then digits; anything else is NaN."""
    match = _INT_PREFIX.match(_js_string(value))
    return float(int(match.group(0))) if match else math.nan


def js_parse_float(value: Any) -> float:
    match = _FLOAT_PREFIX.match(_js_string(value))
    if not match:
        return math.nan
    text = match.group(1)
    return math.inf if text.endswith("Infinity") else float(text)


def parse_args(argv: list) -> dict:
    """Donor parseArgs. A recognised subcommand ends the positional scan; flags after it are read in a second pass."""
    result: dict = {"subcommand": None, "task": None, "args": [], "flags": {}}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in SUBCOMMANDS:
            result["subcommand"] = arg
            result["args"] = [a for a in argv[i + 1:] if not a.startswith("--")]
            j = i + 1
            while j < len(argv):
                fa = argv[j]
                if fa.startswith("--"):
                    key = fa[2:]
                    nxt = argv[j + 1] if j + 1 < len(argv) else None
                    if key in VALUE_FLAGS and nxt and not nxt.startswith("--"):
                        result["flags"][key] = nxt
                        j += 1
                    else:
                        result["flags"][key] = True
                j += 1
            break
        if arg.startswith("--"):
            key = arg[2:]
            nxt = argv[i + 1] if i + 1 < len(argv) else None
            if key in VALUE_FLAGS and nxt and not nxt.startswith("--"):
                result["flags"][key] = nxt
                i += 2
                continue
            result["flags"][key] = True
            i += 1
            continue
        if not result["task"]:  # donor: `if (!result.task)`, so an empty first argument is replaced
            result["task"] = arg
        i += 1
    return result


USAGE = """
SMAG — Supervised Machine Agent Governance

Usage:
  smag "<task>"                          Run task with auto executor selection
  smag --agent <id> "<task>"             Run task with specific executor
  smag --dry-run "<task>"                Show plan without executing
  smag --approve-before-promote "<task>" Require approval before promotion
  smag agents                            List detected executors
  smag run <task.json>                   Run from task spec file
  smag reproduce <task.json> --repeat N   Repeat from controlled fresh baselines
  smag init [--profile <p>] [--force]    Initialize .smag/config.json
  smag issue <number>                    Run task from GitHub issue
  smag pr <number>                       Run task from GitHub PR
  smag mission create                    Persist a mission
  smag mission show                      Show persisted mission state
  smag mission run                       Run a persisted mission
  smag mission actions                   List actions
  smag mission reconcile                 Reconcile mission state
  smag mission approve                   Approve mission
  smag github <action>                   GitHub operations (see smag github --help)
  smag doctor                            Check environment

Options:
  --agent <id>              Use specific executor (codex|opencode|agy)
  --dry-run                 Plan only, no execution
  --approve-before-promote  Require human approval gate before promotion
  --profile <name>          Policy profile (safe|docs|code|destructive)
  --repo <owner/name>       GitHub repo (for issue/pr/github commands)
  --repeat <n>              Repetitions for reproduce (2-100; default 3)
  --output <dir>            Result directory for reproduce

"""


def print_usage() -> str:
    return USAGE


def format_startup_lifecycle_event(event: Any) -> str:
    """Donor printStartupLifecycleEvent, as the text it writes. Returns "" when the donor writes nothing."""
    if not js_truthy(event):
        return ""
    name = event.get("event")
    detail = event.get("detail") if isinstance(event.get("detail"), dict) else {}
    if name == "EXECUTOR_PROCESS_STARTED":
        pid = f" pid={_js_string(detail['pid'])}" if js_truthy(detail.get("pid")) else ""
        return f"EXECUTOR_PROCESS_STARTED{pid}\n"
    if name in ("EXECUTOR_PROCESS_STDOUT", "EXECUTOR_PROCESS_STDERR"):
        label = "EXECUTOR_STDOUT" if name == "EXECUTOR_PROCESS_STDOUT" else "EXECUTOR_STDERR"
        text = detail.get("text")
        if isinstance(text, str) and len(text) > 0:
            return f"{label}: {text if text.endswith(chr(10)) else text + chr(10)}"
        bytes_ = detail.get("bytes")
        size = f" bytes={_js_string(bytes_)}" if isinstance(bytes_, (int, float)) and not isinstance(bytes_, bool) and math.isfinite(bytes_) else ""
        redacted = " redacted" if js_truthy(detail.get("redacted")) else ""
        return f"{label}{size}{redacted}\n"
    if name == "EXECUTOR_PROCESS_EXIT":
        code = detail.get("code")
        return f"EXECUTOR_PROCESS_EXIT code={'null' if code is None else _js_string(code)}\n"
    if name in ("EXECUTOR_PROCESS_TIMEOUT", "EXECUTOR_PROCESS_FAILED"):
        return f"{name}\n"
    if name not in ("SUPERVISOR_STARTING", "SUPERVISOR_READY", "SUPERVISOR_FAILED"):
        return ""
    suffix = ""
    if name == "SUPERVISOR_READY" and js_truthy(detail.get("kind")):
        suffix = f" ({detail['kind']})"
    elif name == "SUPERVISOR_FAILED" and js_truthy(event.get("detail")):
        raw = event.get("detail")
        if isinstance(raw, str):
            suffix = f": {raw}"
        else:
            suffix = ": " + json.dumps(_js_plain(raw), separators=(",", ":"), ensure_ascii=False)
    return f"{name}{suffix}\n"


def format_task_header(task: Any, executor: Mapping[str, Any], target_workspace: str, approve_before_promote: bool) -> str:
    version = executor.get("version")
    lines = [
        "\nSMAG — Supervised Execution",
        f"Workspace:  {target_workspace}",
        f"Task:       {_nullish(task, '(from stdin)')}",
        f"Executor:   {executor.get('name')}{' ' + version if js_truthy(version) else ''}  [{executor.get('id')}]",
    ]
    if approve_before_promote:
        lines.append("Approval:   required before promotion")
    lines.append("")
    return "\n".join(lines) + "\n"


def _display(mapping: Mapping[str, Any], key: str) -> str:
    """JavaScript template-string conversion of a property: an absent key reads "undefined"."""
    if key not in mapping:
        return "undefined"
    value = mapping[key]
    if value is None:
        return "null"
    return _js_string(value)


def format_result(result: Mapping[str, Any], attempts: int) -> str:
    lines = [f"\nFinal decision: {_display(result, 'finalDecision')}"]
    if attempts > 1:
        lines.append(f"Attempts: {attempts}")
    if js_truthy(result.get("reason")):
        lines.append(f"Reason: {result['reason']}")
    if js_truthy(result.get("sessionId")):
        lines.append(f"Session: {result['sessionId']}")
    lines.append("")
    return "\n".join(lines) + "\n" + js_json(result, indent=2) + "\n"


def _truthy_routing_metadata(config: Mapping[str, Any]) -> Any:
    routing = config.get("routing")
    return routing.get("metadata") if isinstance(routing, dict) else None


async def interactive_executor_select(
    discovered: list,
    task: Any,
    cwd: str,
    out: Any,
    err: Any,
    ask: Callable[[str], str],
) -> Optional[dict]:
    """Donor interactiveExecutorSelect. Reached from runTask only when nothing is READY: the prompt branch is kept for
    the donor's behaviour, and it is unreachable from runTask (ADR-0042)."""
    ready = [e for e in discovered if e.get("status") == "READY"]
    if not ready:
        err.write("\nSMAG: No READY executors found.\n")
        for entry in discovered:
            reason = f" — {entry['reason']}" if js_truthy(entry.get("reason")) else ""
            err.write(f"  {entry.get('name')}: {entry.get('status')}{reason}\n")
        err.write("\nRun: smag doctor  for details.\n\n")
        return None

    lines = ["\nSMAG", f"Workspace: {cwd}", f"Task: {_nullish(task, '(none)')}", "", "Executors detected:"]
    for index, entry in enumerate(discovered):
        status = entry.get("status")
        icon = "" if status == "READY" else ("⚠ " if status == "INSTALLED" else "✗ ")
        version = f" ({entry['version']})" if js_truthy(entry.get("version")) else ""
        lines.append(f"[{index + 1}] {icon}{entry.get('name')}{version}  {status}")
    lines.append("")
    out.write("\n".join(lines))

    default_index = discovered.index(ready[0]) + 1
    answer = ask(f"Choose executor [{default_index}]: ").strip()
    choice = default_index if answer == "" else js_parse_int(answer)
    if not math.isfinite(choice) or choice < 1 or choice > len(discovered):
        err.write("smag: invalid selection\n")
        return None
    selected = discovered[int(choice) - 1]
    if selected.get("status") != "READY":
        reason = f": {selected['reason']}" if js_truthy(selected.get("reason")) else ""
        err.write(f'smag: selected executor "{selected.get("name")}" is {selected.get("status")}{reason}\n')
        return None
    return selected


def _stdin_ask(question: str) -> str:
    sys.stdout.write(question)
    sys.stdout.flush()
    return sys.stdin.readline().rstrip("\n")


async def run_agents(cwd: str, out: Any, env: Mapping[str, str]) -> int:
    config = load_config(cwd)
    discovered = await discover_executors({"context": {"config": config}, "env": env})
    lines = ["\nSMAG — Executor Discovery", f"Workspace: {cwd}", ""]
    for entry in discovered:
        status = entry.get("status")
        icon = "✓" if status == "READY" else ("⚠" if status == "INSTALLED" else "✗")
        version = f" ({entry['version']})" if js_truthy(entry.get("version")) else ""
        reason = f" — {entry['reason']}" if js_truthy(entry.get("reason")) else ""
        lines.append(f"  {icon} {entry.get('name')}{version}  [{status}]{reason}")
    lines.append("")
    out.write("\n".join(lines) + "\n")
    return EXIT_CODES["PASS"]


async def run_task(cwd: str, parsed: dict, out: Any, err: Any, env: Mapping[str, str], ask: Callable[[str], str]) -> int:
    """Donor runTask: select the executor, build the runtime and adapter, supervise with retry, and print the result."""
    config = load_config(cwd)
    flags = parsed["flags"]
    is_dry_run = bool(flags.get("dry-run"))
    approve_before_promote = bool(flags.get("approve-before-promote"))
    task = parsed["task"]
    as_json = bool(flags.get("json"))

    preferred = _nullish(flags.get("agent"), _nullish(flags.get("executor"), config.get("executor")))
    discovered = await discover_executors({"context": {"config": config}, "env": env})

    executor: Optional[dict] = None
    routed: Optional[dict] = None
    try:
        routed = resolve_operational_executor_selection(
            explicit_executor=preferred,
            routing_metadata=_truthy_routing_metadata(config),
            discovered=discovered,
        )
        executor = _nullish(routed["executor"], select_executor(None, discovered))
    except ValueError as error:
        routing_required = bool(routed and routed["route"].get("preferredExecutor")) or bool(
            _truthy_routing_metadata(config) and not js_truthy(preferred)
        )
        if not js_truthy(preferred) and not routing_required:
            executor = await interactive_executor_select(discovered, task, cwd, out, err, ask)
            if executor is None:
                return EXIT_CODES["INTERNAL_FAILURE"]
        else:
            err.write(f"smag: {error}\n")
            return EXIT_CODES["INTERNAL_FAILURE"]

    target_workspace = os.path.abspath(os.path.join(cwd, _nullish(config.get("targetWorkspace"), ".")))

    if flags.get("retry") is not None:
        config["maxAttempts"] = js_parse_int(flags["retry"]) + 1
    if flags.get("max-turns") is not None:
        config["maxTurns"] = js_parse_int(flags["max-turns"])
    if flags.get("max-cost") is not None:
        config["maxCostUsd"] = js_parse_float(flags["max-cost"])

    approval = config["approval"] if js_truthy((config.get("approval") or {}).get("required")) else None
    promotion_approval = {"required": True} if approve_before_promote else _nullish(config.get("promotionApproval"), None)
    budget = build_budget_gate({"maxCostUsd": config.get("maxCostUsd"), "currentCostUsd": None})

    runtime = build_executor_runtime(executor, task, config, env=env)
    executor_adapter = build_operational_executor_adapter(executor, runtime, config)

    if not as_json:
        out.write(format_task_header(task, executor, target_workspace, approve_before_promote))

    supervise_input: dict = {
        "workUnitId": f"smag-{time.time_ns() // 1_000_000}",
        "task": task,
        "targetWorkspace": target_workspace,
        "runtime": runtime,
        "policy": config.get("policy"),
        "acceptance": _nullish(config.get("acceptance"), None),
        "completion": _nullish(config.get("completion"), {"mode": "mutation-or-acceptance"}),
        "approval": approval,
        "promotionApproval": promotion_approval,
        "isolation": _nullish(config.get("isolation"), None),
        "harness": _nullish(config.get("harness"), None),
        "budget": budget,
        "dryRun": is_dry_run,
    }
    max_attempts = _nullish(config.get("maxAttempts"), 1)
    executor_id = executor.get("id")

    async def supervise_once(*_args: Any) -> dict:  # run_with_retry passes attempt data; the donor ignores it
        supervise_input["budget"] = build_budget_gate({"maxCostUsd": config.get("maxCostUsd"), "currentCostUsd": None})
        session = create_supervisor_session(
            supervise_input,
            {
                "executor": executor,
                "executorAdapter": executor_adapter,
                "readinessProbe": None if executor_id in ("mini-swe", "swe-agent")
                else create_executor_readiness_probe(parent_env=env),
                "onEvent": None if as_json else (lambda event: out.write(format_startup_lifecycle_event(event))),
            },
        )
        await session.build()
        return await session.run()

    retry_result = await run_with_retry(supervise_once, {"maxAttempts": max_attempts})
    attempts = retry_result.get("attempts") or []
    last = attempts[-1].get("result") if attempts else None
    raw = _nullish(last, _NO_DECISION_RESULT)

    spec = _build_spec(task, raw, executor, retry_result.get("totalAttempts"))
    if as_json:
        out.write(js_json(spec, indent=2) + "\n")
    else:
        out.write(format_result(spec, retry_result.get("totalAttempts")))
    return exit_code_for(spec.get("finalDecision"))


_SPEC_FIELDS = (
    ("workUnitId", "workUnitId"),
    ("baseline", "baselineIdentity"),
    ("sessionId", "sessionId"),
    ("provenance", "provenance"),
    ("evidencePackage", "evidencePackage"),
    ("isolation", "isolationResult"),
    ("proposedChanges", "proposedChanges"),
    ("auditedChanges", "auditedChanges"),
    ("auditResult", "auditResult"),
    ("supervisorCompletion", "supervisorCompletion"),
    ("approval", "nativeApproval"),
    ("promotionApproval", "promotionApproval"),
    ("budget", "budgetResult"),
    ("risk", "riskResult"),
    ("promotion", "promotionResult"),
    ("targetAcceptance", "targetAcceptance"),
    ("finalDecision", "finalDecision"),
    ("timings", "timings"),
    ("supervisorLifecycle", "supervisorLifecycle"),
    ("reason", "reason"),
)


def _build_spec(task: Any, raw: Mapping[str, Any], executor: Mapping[str, Any], total_attempts: Any) -> dict:
    """Donor specResult. A field the donor leaves undefined is omitted, as JSON.stringify omits it."""
    spec: dict = {"task": task}
    for key, raw_key in _SPEC_FIELDS:
        if raw_key in raw:
            spec[key] = raw[raw_key]
    spec["executor"] = executor.get("id")
    if executor.get("version") is not None:
        spec["executorVersion"] = executor["version"]
    spec["attempt"] = total_attempts
    spec["acceptance"] = {
        **({"staging": raw["stagingAcceptance"]} if "stagingAcceptance" in raw else {}),
        **({"target": raw["targetAcceptance"]} if "targetAcceptance" in raw else {}),
    }
    return spec


async def run_file(cwd: str, parsed: dict, out: Any, err: Any, env: Mapping[str, str], ask: Callable[[str], str]) -> int:
    """Donor runFile: a task JSON file is a supervisor spec; any other text is a task description."""
    args = parsed["args"]
    if not args:
        err.write("smag run: task text or task JSON path required\n")
        return EXIT_CODES["INTERNAL_FAILURE"]
    first, rest = args[0], args[1:]
    task_path = os.path.abspath(os.path.join(cwd, first))
    is_file = False
    try:
        is_file = stat.S_ISREG(os.stat(task_path).st_mode)  # donor: (await fs.stat(p)).isFile()
    except OSError:
        if first.lower().endswith(".json"):
            err.write(f"smag run: task file not found: {task_path}\n")
            return EXIT_CODES["INTERNAL_FAILURE"]

    if not is_file:
        return await run_task(cwd, {**parsed, "subcommand": None, "args": [], "task": " ".join([first, *rest])}, out, err, env, ask)

    try:
        with open(task_path, encoding="utf-8") as handle:
            spec = json.loads(handle.read())
        session = create_supervisor_session(spec, {"readinessProbe": create_executor_readiness_probe(parent_env=env)})
        await session.build()
        result = await session.run()
        out.write(js_json(result, indent=2) + "\n")
        return exit_code_for(result.get("finalDecision"))
    except Exception as error:  # the donor reports any failure as an internal failure
        err.write(f"smag run: {error}\n")
        return EXIT_CODES["INTERNAL_FAILURE"]


def main(argv: list, *, cwd: str, out: Any = None, err: Any = None, env: Optional[Mapping[str, str]] = None,
         ask: Optional[Callable[[str], str]] = None) -> int:
    """Donor main. Returns the exit code. ``out``/``err`` default to the process streams."""
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    env = os.environ if env is None else env
    ask = _stdin_ask if ask is None else ask
    parsed = parse_args(argv)

    if parsed["flags"].get("version"):
        err.write("smag --version: not ported to smag-rex yet (ADR-0042)\n")
        return EXIT_CODES["INTERNAL_FAILURE"]
    subcommand = parsed["subcommand"]
    if subcommand == "agents":
        return asyncio.run(run_agents(cwd, out, env))
    if subcommand == "run":
        return asyncio.run(run_file(cwd, parsed, out, err, env, ask))
    if subcommand in NOT_PORTED_SUBCOMMANDS:
        err.write(f"smag {subcommand}: not ported to smag-rex yet (ADR-0042)\n")
        return EXIT_CODES["INTERNAL_FAILURE"]
    if parsed["task"] is not None:
        return asyncio.run(run_task(cwd, parsed, out, err, env, ask))

    out.write(print_usage())
    return EXIT_CODES["PASS"] if parsed["flags"].get("help") else EXIT_CODES["INTERNAL_FAILURE"]


if __name__ == "__main__":  # python -m smag_rex.smag_cli <args>
    sys.exit(main(sys.argv[1:], cwd=os.getcwd()))
