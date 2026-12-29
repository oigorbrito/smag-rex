"""Native coding executor: a Responses-API tool loop over the capability boundary.

Ported from smag-governance/src/native-executor.mjs. The tool contract (names, schemas, instructions) is loaded from
``data/native_executor_contract.json``, which was extracted from the source file, so the model sees the same text.

Declared divergences and limits:

* The source's local helpers (listFiles, readFile, writeFile, replaceText, runCommand, resolveWorkspacePath) are dead
  code: every tool call goes through the capability boundary. They are not ported.
* ``run_command`` runs the program directly (no shell) with the source's environment filter. It is not allowlisted:
  the native executor's authority over commands is the boundary's, not a command list. This is the source's design;
  recorded here because it is a wider surface than the mini-SWE broker.
* Argument JSON errors carry the engine's message text (Node and Python differ); the tests check the failure, not text.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

from .capability_boundary import create_smag_capability_boundary
from .mini_swe_command_broker import js_parse_int, js_trim, js_trim_end, js_truthy
from .provider_layer import create_responses_provider

_CONTRACT_PATH = Path(__file__).resolve().parent / "data" / "native_executor_contract.json"
_CONTRACT = json.loads(_CONTRACT_PATH.read_text(encoding="utf-8"))

VERSION: str = _CONTRACT["VERSION"]
DEFAULT_API_URL: str = _CONTRACT["DEFAULT_API_URL"]
DEFAULT_MODEL: str = _CONTRACT["DEFAULT_MODEL"]
MAX_OUTPUT_CHARS: int = _CONTRACT["MAX_OUTPUT_CHARS"]
TOOLS: list = _CONTRACT["TOOLS"]
INSTRUCTIONS: str = _CONTRACT["INSTRUCTIONS"]

_TURN_LIMIT_MESSAGE = "maximum native executor turns reached without completion"


class NativeExecutorError(Exception):
    """A failure the source reports with exit code 2 (``fail()``)."""


def _or(value: Any, default: Any) -> Any:
    """JavaScript ``value || default``."""
    return value if js_truthy(value) else default


def _get(args: Any, name: str) -> Any:
    if args is None:
        raise TypeError("Cannot read properties of null (reading '" + name + "')")
    if isinstance(args, dict):
        return args.get(name)
    return None


def json_stringify(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


async def execute_tool(name: Any, args: Any, boundary: Any) -> Any:
    if name == "list_files":
        return await boundary.list_files(_or(_get(args, "path"), "."), _or(_get(args, "depth"), 3))
    if name == "read_file":
        return await boundary.read_file(_get(args, "path"), _get(args, "start_line"), _get(args, "end_line"))
    if name == "write_file":
        return await boundary.write_file(_get(args, "path"), _get(args, "content"))
    if name == "replace_text":
        return await boundary.replace_text(_get(args, "path"), _get(args, "old_text"), _get(args, "new_text"))
    if name == "search":
        return await boundary.search(_get(args, "pattern"), _or(_get(args, "path"), "."))
    if name == "run_command":
        return await boundary.run_command(
            _get(args, "command"),
            _or(_get(args, "args"), []),
            _or(_get(args, "timeout_ms"), 30000),
        )
    raise RuntimeError("unknown tool: " + str(name))


def _extract_output_text(response: dict) -> str:
    parts: list = []
    for item in response.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for content in item.get("content") or []:
            if isinstance(content, dict) and content.get("type") == "output_text" and isinstance(content.get("text"), str):
                parts.append(content["text"])
    return "\n".join(parts)


async def run_native_executor(
    *,
    task: str,
    provider: dict,
    boundary: Any,
    max_turns: int = 20,
    instructions: str = INSTRUCTIONS,
    tools: list = TOOLS,
) -> dict:
    """Run the loop. Returns ``{"text": str | None, "sessionID": str}``; raises NativeExecutorError at the turn limit."""
    previous_response_id: Any = None
    input_: Any = task

    for _turn in range(1, max_turns + 1):
        request: dict = {"instructions": instructions, "input": input_, "tools": tools, "tool_choice": "auto"}
        if js_truthy(previous_response_id):
            request["previous_response_id"] = previous_response_id
        result = await provider["request"](request)
        response = result["payload"]

        calls = [item for item in (response.get("output") or []) if isinstance(item, dict) and item.get("type") == "function_call"]
        if not calls:
            text = _extract_output_text(response)
            session = response.get("id")
            return {
                "text": js_trim_end(text) + "\n" if text else None,
                "sessionID": str(session) if js_truthy(session) else "unknown",
            }

        outputs: list = []
        for call in calls:
            try:
                parsed = json.loads(call.get("arguments") or "{}")
                tool_result = await execute_tool(call.get("name"), parsed, boundary)
            except Exception as error:  # noqa: BLE001 - the source returns every tool failure to the model
                tool_result = {"ok": False, "error": str(error)}
            outputs.append({
                "type": "function_call_output",
                "call_id": call.get("call_id"),
                "output": json_stringify(tool_result),
            })

        previous_response_id = response.get("id")
        input_ = outputs

    raise NativeExecutorError(_TURN_LIMIT_MESSAGE)


def _parse_positive_int(value: Any, fallback: int) -> int:
    parsed = js_parse_int(value if js_truthy(value) else "")
    return parsed if parsed is not None and parsed > 0 else fallback


async def run_cli(argv: list, env: dict, cwd: str, *, fetch_impl: Any = None) -> tuple:
    """The source's ``main``: returns ``(exit_code, stdout, stderr)``."""
    if "--version" in argv or (argv and argv[0] == "version"):
        return 0, "smag-native " + VERSION + "\n", ""

    args = argv[1:] if argv and argv[0] == "run" else argv
    task = js_trim(" ".join(args)) or js_trim(str(_or(env.get("SMAG_TASK"), "")))
    if not task:
        return 2, "", "smag-native: task is required\n"

    try:
        provider = create_responses_provider(
            kind=_or(env.get("SMAG_NATIVE_PROVIDER"), "cloud"),
            api_url=_or(env.get("SMAG_NATIVE_API_URL"), DEFAULT_API_URL),
            api_key=_or(env.get("OPENAI_API_KEY"), _or(env.get("SMAG_NATIVE_API_KEY"), None)),
            model=_or(env.get("SMAG_NATIVE_MODEL"), DEFAULT_MODEL),
            fetch_impl=fetch_impl,
        )
    except Exception as error:  # noqa: BLE001
        return 1, "", "smag-native: " + str(error) + "\n"

    max_turns = _parse_positive_int(env.get("SMAG_MAX_TURNS"), 20)
    boundary = create_smag_capability_boundary(cwd, network="deny", environment=env)
    try:
        outcome = await run_native_executor(task=task, provider=provider, boundary=boundary, max_turns=max_turns)
    except NativeExecutorError as error:
        return 2, "", "smag-native: " + str(error) + "\n"
    except Exception as error:  # noqa: BLE001
        return 1, "", "smag-native: " + str(error) + "\n"

    out = (outcome["text"] or "") + "sessionID=" + outcome["sessionID"] + "\n"
    return 0, out, ""


def main() -> int:
    import asyncio

    code, out, err = asyncio.run(run_cli(sys.argv[1:], dict(os.environ), os.getcwd()))
    if out:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    return code


if __name__ == "__main__":
    sys.exit(main())
