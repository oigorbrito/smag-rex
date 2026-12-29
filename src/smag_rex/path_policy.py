"""Protected-path policy, ported from smag-governance/src/path-policy.mjs.

Semantics are kept equivalent to the source module and checked by a parity
fixture generated from that module (see tests/test_path_policy.py).

Fail-closed rules:
- malformed, empty, NUL-containing, absolute, drive-letter, UNC and ``.git``
  paths are rejected before any allow/deny evaluation;
- ``..`` and ``.`` segments are rejected;
- any path that matches no rule is denied (``default-deny``).

Evaluation order: override > deny > allow > default-deny.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from typing import Any, Optional

NUL = "\u0000"


class PolicyError(ValueError):
    """Raised when a policy pattern or policy shape is invalid."""


@dataclass(frozen=True)
class Pattern:
    raw: str
    value: str
    is_prefix: bool
    is_glob: bool
    regex: Optional[re.Pattern]


@dataclass(frozen=True)
class CompiledPolicy:
    allow: tuple = field(default_factory=tuple)
    deny: tuple = field(default_factory=tuple)
    overrides: tuple = field(default_factory=tuple)
    ignore: tuple = field(default_factory=tuple)


@dataclass(frozen=True)
class Verdict:
    ok: bool
    allowed: bool
    reason: Optional[str]
    path: Optional[str]
    matched: Optional[str]


@dataclass(frozen=True)
class Normalized:
    ok: bool
    reason: Optional[str]
    value: Optional[str]


def _platform(options: dict) -> str:
    return options.get("platform", sys.platform)


def _is_absolute_like(value: str) -> bool:
    return bool(
        re.match(r"^[a-zA-Z]:[\\/]", value)
        or value.startswith("/")
        or value.startswith("\\\\")
        or re.match(r"^[a-zA-Z]+://", value)
    )


def normalize_governed_path(value: Any, options: Optional[dict] = None) -> Normalized:
    options = options or {}
    platform = _platform(options)
    if not isinstance(value, str):
        return Normalized(False, "malformed-path", None)
    if len(value) == 0:
        return Normalized(False, "empty-path", None)
    if NUL in value:
        return Normalized(False, "nul-byte", None)

    slashed = value.replace("\\", "/")
    lower = slashed.lower() if platform == "win32" else slashed
    if _is_absolute_like(slashed):
        return Normalized(False, "absolute-path", None)
    if lower.startswith("//"):
        return Normalized(False, "absolute-path", None)

    parts = [p for p in lower.split("/") if len(p) > 0]
    if any(p in (".", "..") for p in parts):
        return Normalized(False, "escape-path", None)
    if any(p == ".git" for p in parts):
        return Normalized(False, "forbidden-path", None)

    return Normalized(True, None, lower)


def _glob_to_regex(pattern: str) -> re.Pattern:
    parts = []
    i = 0
    while i < len(pattern):
        char = pattern[i]
        nxt = pattern[i + 1] if i + 1 < len(pattern) else ""
        if char == "*" and nxt == "*":
            parts.append(".*")
            i += 2
            continue
        if char == "*":
            parts.append("[^/]*")
            i += 1
            continue
        if char in "\\^$+?.()|{}[]":
            parts.append("\\" + char)
        else:
            parts.append(char)
        i += 1
    return re.compile("^" + "".join(parts) + "$")


def _normalize_pattern(pattern: Any, platform: str) -> Pattern:
    if not isinstance(pattern, str):
        raise PolicyError("path policy pattern must be a string")
    if len(pattern) == 0:
        raise PolicyError("path policy pattern cannot be empty")
    if NUL in pattern:
        raise PolicyError("path policy pattern cannot contain NUL bytes")
    slashed = pattern.replace("\\", "/")
    lower = slashed.lower() if platform == "win32" else slashed
    if _is_absolute_like(slashed) or lower.startswith("//"):
        raise PolicyError(f"absolute policy pattern is not allowed: {pattern}")
    trimmed = lower.rstrip("/")
    if any(p in (".", "..") for p in trimmed.split("/")):
        raise PolicyError(f"path policy pattern cannot contain dot segments: {pattern}")
    is_prefix = lower.endswith("/")
    is_glob = (not is_prefix) and ("*" in lower)
    regex = _glob_to_regex(lower) if is_glob else None
    return Pattern(raw=pattern, value=lower, is_prefix=is_prefix, is_glob=is_glob, regex=regex)


def _normalize_patterns(patterns: Any, platform: str) -> tuple:
    if not isinstance(patterns, list):
        raise PolicyError("path policy must use array patterns")
    return tuple(_normalize_pattern(p, platform) for p in patterns)


def compile_path_policy(policy: Optional[dict] = None, options: Optional[dict] = None) -> CompiledPolicy:
    # Declared divergence D-PP-1: JavaScript throws for a null policy; this port treats None as an empty policy,
    # which evaluates to default-deny. Recorded in tests/fixtures/path_policy_null_parity.json.
    # Other non-object inputs behave as in JavaScript: a property read on them yields undefined, so the lists are empty.
    policy = policy if isinstance(policy, dict) else {}
    options = options or {}
    platform = _platform(options)
    return CompiledPolicy(
        allow=_normalize_patterns(_list_or_empty(policy, "allow"), platform),
        deny=_normalize_patterns(_list_or_empty(policy, "deny"), platform),
        overrides=_normalize_patterns(_list_or_empty(policy, "overrides"), platform),
        ignore=_normalize_patterns(_list_or_empty(policy, "ignore"), platform),
    )


def _list_or_empty(policy: dict, key: str) -> Any:
    """JavaScript ``policy.key ?? []``: null and a missing key both yield an empty list."""
    value = policy.get(key)
    return [] if value is None else value


def _matches(candidate: str, pattern: Pattern) -> bool:
    if pattern.is_prefix:
        prefix = pattern.value[:-1]
        return candidate == prefix or candidate.startswith(prefix + "/")
    if pattern.regex is not None:
        return pattern.regex.match(candidate) is not None
    return candidate == pattern.value


def _match_first(candidate: str, patterns: tuple) -> Optional[str]:
    for pattern in patterns:
        if _matches(candidate, pattern):
            return pattern.raw
    return None


def _verdict(path: str, allowed: bool, reason: str, matched: Optional[str]) -> Verdict:
    return Verdict(ok=allowed, allowed=allowed, reason=reason, path=path, matched=matched)


def evaluate_path_policy(value: Any, policy: Any = None, options: Optional[dict] = None) -> Verdict:
    normalized = normalize_governed_path(value, options)
    if not normalized.ok:
        return Verdict(ok=False, allowed=False, reason=normalized.reason, path=None, matched=None)

    compiled = policy if isinstance(policy, CompiledPolicy) else compile_path_policy(policy, options)
    candidate = normalized.value
    override = _match_first(candidate, compiled.overrides)
    if override is not None:
        return _verdict(candidate, True, "override", override)
    deny = _match_first(candidate, compiled.deny)
    if deny is not None:
        return _verdict(candidate, False, "deny", deny)
    allow = _match_first(candidate, compiled.allow)
    if allow is not None:
        return _verdict(candidate, True, "allow", allow)
    return _verdict(candidate, False, "default-deny", None)


def is_ignored_path(value: Any, policy: Any = None, options: Optional[dict] = None) -> bool:
    normalized = normalize_governed_path(value, options)
    if not normalized.ok:
        return False
    compiled = policy if isinstance(policy, CompiledPolicy) else compile_path_policy(policy, options)
    return _match_first(normalized.value, compiled.ignore) is not None


def validate_policy_shape(policy: Any) -> dict:
    try:
        compile_path_policy(policy)
    except PolicyError as error:
        return {"ok": False, "reason": str(error)}
    except (AttributeError, TypeError) as error:
        return {"ok": False, "reason": str(error) or "invalid-policy"}
    return {"ok": True, "reason": None}
