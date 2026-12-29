"""Operator supervision configuration, ported from operator-supervision.mjs (ADR-0032).

Declared divergences (ADR-0032):
- D-OS-1 config parse errors: the source reports ``JSON.parse`` messages verbatim. The port keeps the prefix
  ``mission supervision config load failed:`` and the cause text is the Python parser's text; the fixture compares the
  prefix only for parse failures.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from .js_values import UNDEFINED, is_nullish, js_string, nullish, opt

CONFIG_FILENAME = ".smag/config.json"
RETRY_KEYS = {"maxAttempts", "noProgress"}
NO_PROGRESS_KEYS = {"maxConsecutiveIdentical", "response"}
MAX_SAFE = 2**53 - 1


class SupervisionConfigError(Exception):
    pass


def _is_safe_integer(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and not value.is_integer():
        return False
    return abs(value) <= MAX_SAFE


async def resolve_mission_supervision_options(directory: str, options: Optional[dict] = None) -> dict:
    options = {} if options is None else options
    if not is_nullish(options.get("retry", UNDEFINED)):
        return options

    config_path = Path(directory) / CONFIG_FILENAME
    try:
        raw_config = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return options
    except (OSError, ValueError) as error:
        raise SupervisionConfigError(f"mission supervision config load failed: {error}") from error

    raw_retry = opt(opt(raw_config, "supervision"), "retry")
    if is_nullish(raw_retry):
        return options
    return {**options, "retry": normalize_operator_retry(raw_retry)}


def normalize_operator_retry(raw_retry: Any) -> dict:
    if not isinstance(raw_retry, dict):
        raise SupervisionConfigError("supervision.retry must be an object")
    unsupported = [key for key in raw_retry if key not in RETRY_KEYS]
    if unsupported:
        raise SupervisionConfigError(f"supervision.retry contains unsupported fields: {', '.join(unsupported)}")

    max_attempts = nullish(raw_retry.get("maxAttempts", UNDEFINED), 1)
    if not _is_safe_integer(max_attempts) or max_attempts < 1:
        raise SupervisionConfigError("supervision.retry.maxAttempts must be a positive safe integer")

    no_progress = _normalize_no_progress(raw_retry.get("noProgress", UNDEFINED))
    result: dict = {"maxAttempts": max_attempts}
    if no_progress is not None:
        result["noProgress"] = no_progress
    return result


def _normalize_no_progress(raw: Any) -> Optional[dict]:
    if is_nullish(raw) or raw is False:
        return None
    if raw is True:
        return {"maxConsecutiveIdentical": 2, "response": "BLOCK"}
    if not isinstance(raw, dict):
        raise SupervisionConfigError("supervision.retry.noProgress must be an object, true, or false")
    unsupported = [key for key in raw if key not in NO_PROGRESS_KEYS]
    if unsupported:
        raise SupervisionConfigError(
            f"supervision.retry.noProgress contains unsupported fields: {', '.join(unsupported)}")
    response = nullish(raw.get("response", UNDEFINED), "BLOCK")
    if response != "BLOCK":
        raise SupervisionConfigError(
            "operator supervision config currently supports noProgress.response=BLOCK only; "
            "REPLAN requires an explicitly wired planner provider")
    max_identical = nullish(raw.get("maxConsecutiveIdentical", UNDEFINED), 2)
    if not _is_safe_integer(max_identical) or max_identical < 2:
        raise SupervisionConfigError(
            "supervision.retry.noProgress.maxConsecutiveIdentical must be a safe integer >= 2")
    return {"maxConsecutiveIdentical": max_identical, "response": "BLOCK"}
