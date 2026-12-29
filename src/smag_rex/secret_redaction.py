"""Secret redaction, ported from smag-governance/src/secret-redaction.mjs.

Scope (same as the source): exact-match redaction of known secret values,
plus collection of values from sensitive-looking environment keys. Transformed
secrets (encoded, split, reformatted) are outside scope by design.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, Optional

DEFAULT_SENSITIVE_KEY = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|private[_-]?key|credential|authorization)",
    re.IGNORECASE,
)
REDACTION = "[REDACTED]"


def collect_sensitive_values(
    env: Optional[Mapping[str, Any]] = None,
    sensitive_env_keys: Optional[Iterable[str]] = None,
    sensitive_values: Optional[Iterable[str]] = None,
) -> list:
    env = env if isinstance(env, Mapping) else {}
    explicit = set(sensitive_env_keys or [])
    values = []
    seen = set()

    def add(value: str) -> None:
        if value not in seen:
            seen.add(value)
            values.append(value)

    for key, value in env.items():
        if not isinstance(value, str) or len(value) == 0:
            continue
        if key in explicit or DEFAULT_SENSITIVE_KEY.search(key):
            add(value)

    for value in sensitive_values or []:
        if isinstance(value, str) and len(value) > 0:
            add(value)

    return sorted(values, key=len, reverse=True)


def _normalize_secrets(values: Any) -> list:
    if not isinstance(values, list):
        return []
    unique = []
    seen = set()
    for value in values:
        if isinstance(value, str) and len(value) > 0 and value not in seen:
            seen.add(value)
            unique.append(value)
    return sorted(unique, key=len, reverse=True)


def redact_known_values(value: Any, sensitive_values: Any = None) -> Any:
    if not isinstance(value, str) or len(value) == 0:
        return value
    output = value
    for secret in _normalize_secrets(sensitive_values if sensitive_values is not None else []):
        output = output.replace(secret, REDACTION)
    return output


def redact_known_values_deep(value: Any, sensitive_values: Any = None) -> Any:
    secrets = _normalize_secrets(sensitive_values if sensitive_values is not None else [])
    return _redact_deep(value, secrets, {})


def _redact_deep(value: Any, secrets: list, seen: dict) -> Any:
    if isinstance(value, str):
        return redact_known_values(value, secrets)
    if isinstance(value, (bytes, bytearray)):
        text = bytes(value).decode("utf-8", errors="replace")
        return redact_known_values(text, secrets).encode("utf-8")
    if value is None or not isinstance(value, (dict, list)):
        return value
    if id(value) in seen:
        return "[CIRCULAR]"

    if isinstance(value, list):
        output_list: list = []
        seen[id(value)] = output_list
        for entry in value:
            output_list.append(_redact_deep(entry, secrets, seen))
        return output_list

    output_dict: dict = {}
    seen[id(value)] = output_dict
    for key, entry in value.items():
        output_dict[key] = _redact_deep(entry, secrets, seen)
    return output_dict
