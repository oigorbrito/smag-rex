"""Executor harness and trajectory guard, ported from smag-governance/src/executor-harness.mjs (ADR-0027).

Declared divergences (recorded in ADR-0027, each with a fixture row that shows the source outcome):
- D-HAR-1: the source orders directory entries with ``localeCompare`` (ICU). This port reproduces ICU for printable
  ASCII names only, measured against Node in tests/fixtures/executor_collation_parity.json. A directory entry with a
  non-ASCII or control character name raises ``UnsupportedCollationError`` (fail-closed) instead of being ordered.
- D-HAR-2: ``buildExecutorHarness`` is synchronous here. The source's awaits only wrap filesystem calls that this port
  performs synchronously; the result is identical.
"""

from __future__ import annotations

import math
import os
import posixpath
import re
import hashlib
from functools import cmp_to_key
from typing import Any

from .js_values import (UNDEFINED, is_nullish, is_positive_integer, js_num, js_string, js_truthy, member, nullish, opt,
                        utf16_sort_key)
from .mini_swe_command_broker import js_trim
from .path_policy import compile_path_policy, evaluate_path_policy

DEFAULT_CONTEXT_CHARS = 12000
DEFAULT_MAX_FILES = 80
DEFAULT_MAX_SCANNED_FILES = 4000
DEFAULT_MAX_SCANNED_BYTES = 4 * 1024 * 1024
DEFAULT_MAX_FILE_BYTES = 256 * 1024
TEXT_EXTENSIONS = frozenset([
    ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".py", ".rs", ".go", ".java", ".kt", ".kts",
    ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php",
    ".json", ".yaml", ".yml", ".toml", ".md",
])
SKIPPED_NAMES = frozenset([".git", "node_modules", ".venv", "dist", "build"])
MAX_SYMBOLS = 16

# ECMAScript WhiteSpace and LineTerminator, used for \s (regex) and for line starts (^ with the m flag).
_JS_WS = r"[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]"
_JS_LINE_START = r"(?:\A|(?<=[\n\r\u2028\u2029]))"
_JS_WS_PLUS = re.compile(_JS_WS + "+")

# Printable ASCII in ICU root collation order (measured: node -e 'sorted printable ASCII with localeCompare').
_ICU_ASCII_ORDER = " _-,;:!?.'\"()[]{}@*/\\&#%`^+<=>|~$0123456789aAbBcCdDeEfFgGhHiIjJkKlLmMnNoOpPqQrRsStTuUvVwWxXyYzZ"
_ICU_RANK = {ch: i for i, ch in enumerate(_ICU_ASCII_ORDER)}


class UnsupportedCollationError(ValueError):
    """A directory entry name the port cannot order the way ICU does (D-HAR-1)."""


class HarnessGuardError(Exception):
    """Raised with the source's exact message by the trajectory guard."""


def _icu_key(text: str) -> tuple:
    for ch in text:
        if not (" " <= ch <= "~"):
            raise UnsupportedCollationError(f"non-printable-ASCII name cannot be collated: {text!r}")
    primary = [_ICU_RANK[ch.lower()] if ch.isalpha() else _ICU_RANK[ch] for ch in text]
    tertiary = [0 if (ch.islower() or not ch.isalpha()) else 1 for ch in text]
    return (primary, tertiary, text)


def locale_compare(a: str, b: str) -> int:
    ka, kb = _icu_key(a), _icu_key(b)
    if ka[0] != kb[0]:
        return -1 if ka[0] < kb[0] else 1
    if ka[1] != kb[1]:
        return -1 if ka[1] < kb[1] else 1
    return (a > b) - (a < b)


def _positive(value: Any, name: str) -> Any:
    if not is_positive_integer(value):
        raise TypeError(f"executor harness {name} must be a positive integer")
    return value


def _arg(options: Any, key: str, default: Any) -> Any:
    """Destructuring default: applies only when the key is absent (undefined); null is kept.
    A non-object argument has no properties, so every default applies (as in JavaScript)."""
    value = options.get(key, UNDEFINED) if isinstance(options, dict) else UNDEFINED
    return default if value is UNDEFINED else value


def build_executor_harness(input_: Any) -> dict:
    if is_nullish(input_):
        raise TypeError("Cannot destructure property of null or undefined")
    workspace_root = opt(input_, "workspaceRoot")
    if not isinstance(workspace_root, str) or not js_trim(workspace_root):
        raise TypeError("executor harness requires workspaceRoot")

    task = nullish(opt(input_, "task"), "")
    policy = _arg(input_, "policy", {})
    acceptance = _arg(input_, "acceptance", {})
    max_context = _arg(input_, "maxContextChars", DEFAULT_CONTEXT_CHARS)
    max_files = _arg(input_, "maxFiles", DEFAULT_MAX_FILES)
    max_scanned_files = _arg(input_, "maxScannedFiles", DEFAULT_MAX_SCANNED_FILES)
    max_scanned_bytes = _arg(input_, "maxScannedBytes", DEFAULT_MAX_SCANNED_BYTES)
    max_file_bytes = _arg(input_, "maxFileBytes", DEFAULT_MAX_FILE_BYTES)
    for name, value in (("maxContextChars", max_context), ("maxFiles", max_files),
                        ("maxScannedFiles", max_scanned_files), ("maxScannedBytes", max_scanned_bytes),
                        ("maxFileBytes", max_file_bytes)):
        _positive(value, name)
    max_mutations = opt(input_, "maxMutations")
    if not is_nullish(max_mutations):
        _positive(max_mutations, "maxMutations")

    if policy is None:
        # JavaScript: compilePathPolicy(null) throws reading "allow" (see D-PP-1 for the path-policy module).
        raise TypeError("Cannot read properties of null (reading 'allow')")
    compiled = compile_path_policy(policy if isinstance(policy, dict) else {})

    repo = _build_repository_map(workspace_root, js_string(task), {
        "maxContextChars": max_context, "maxFiles": max_files, "maxScannedFiles": max_scanned_files,
        "maxScannedBytes": max_scanned_bytes, "maxFileBytes": max_file_bytes, "policy": compiled,
    })

    limits_max_mutations = max_mutations if is_positive_integer(max_mutations) else 24
    policy_dict = policy if isinstance(policy, dict) else {}
    return {
        "schemaVersion": 1,
        "variant": "aci-symbol-map-lrv-v1",
        "strategy": "localize-repair-validate",
        "phases": [
            {"id": "localize", "objective": "Identify the smallest relevant files/symbols before mutation.",
             "requiredEvidence": ["repository observation"]},
            {"id": "repair", "objective": "Make the smallest policy-compliant staged change that addresses the task.",
             "requiredEvidence": ["staged mutation"]},
            {"id": "validate",
             "objective": "Re-observe the changed area and defer final acceptance to the SMAG acceptance gates.",
             "requiredEvidence": ["post-change observation"]},
        ],
        "limits": {
            "maxMutations": limits_max_mutations,
            "maxContextChars": max_context,
            "maxFiles": max_files,
            "maxScannedFiles": max_scanned_files,
            "maxScannedBytes": max_scanned_bytes,
            "maxFileBytes": max_file_bytes,
        },
        "constraints": {
            "allowedPaths": _normalize_patterns(policy_dict.get("allow")),
            "deniedPaths": _normalize_patterns(policy_dict.get("deny")),
            "acceptanceConfigured": bool(js_truthy(opt(acceptance, "staging")) or js_truthy(opt(acceptance, "target"))),
            "executorCannotPromote": True,
            "executorCannotApprove": True,
        },
        "repository": repo,
    }


def _normalize_patterns(value: Any) -> list:
    if not isinstance(value, list):
        return []
    return sorted((item for item in value if isinstance(item, str)), key=utf16_sort_key)


def _build_repository_map(root: str, task: str, options: dict) -> dict:
    scan = {"scannedFiles": 0, "scannedBytes": 0, "skippedLargeFiles": 0, "scanTruncated": False}
    files: list = []
    _collect_files(root, "", root, files, scan, options["maxScannedFiles"])

    terms = _task_terms(task)
    candidates: list = []
    policy_omitted = 0
    for rel in files:
        if not evaluate_path_policy(rel, options["policy"]).allowed:
            policy_omitted += 1
            continue
        if posixpath.splitext(posixpath.basename(rel))[1].lower() not in TEXT_EXTENSIONS:
            continue
        full = os.path.join(root, rel)
        try:
            st = os.stat(full)
        except OSError:
            continue
        if not _is_regular(st.st_mode):
            continue
        if st.st_size > options["maxFileBytes"]:
            scan["skippedLargeFiles"] += 1
            continue
        if scan["scannedBytes"] + st.st_size > options["maxScannedBytes"]:
            scan["scanTruncated"] = True
            break
        text = _read_text(full)
        scan["scannedBytes"] += st.st_size
        symbols = _extract_symbols(rel, text)
        candidates.append({"path": rel, "symbols": symbols, "score": _relevance(rel, symbols, terms)})

    candidates.sort(key=cmp_to_key(lambda a, b: (b["score"] - a["score"]) or locale_compare(a["path"], b["path"])))

    selected: list = []
    chars = 0
    for candidate in candidates[: options["maxFiles"]]:
        line = _render(candidate)
        if selected and chars + len(line) > options["maxContextChars"]:
            break
        selected.append({"path": candidate["path"], "symbols": candidate["symbols"]})
        chars += len(line)

    return {
        "mapKind": "deterministic-symbol-map",
        "budgetChars": options["maxContextChars"],
        "totalCandidateFiles": len(candidates),
        "policyOmittedFiles": policy_omitted,
        "scannedFiles": scan["scannedFiles"],
        "scannedBytes": scan["scannedBytes"],
        "skippedLargeFiles": scan["skippedLargeFiles"],
        "scanTruncated": scan["scanTruncated"],
        "selectedFiles": selected,
        "rendered": "\n".join(_render(entry) for entry in selected),
    }


def _is_regular(mode: int) -> bool:
    import stat as stat_module
    return stat_module.S_ISREG(mode)


def _read_text(full: str) -> str:
    try:
        with open(full, "rb") as handle:
            return handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _collect_files(root: str, prefix: str, current: str, output: list, scan: dict, max_scanned_files: int) -> None:
    if scan["scanTruncated"]:
        return
    with os.scandir(current) as iterator:
        entries = list(iterator)
    entries.sort(key=cmp_to_key(lambda a, b: locale_compare(a.name, b.name)))
    for entry in entries:
        if scan["scanTruncated"]:
            return
        if entry.name in SKIPPED_NAMES:
            continue
        rel = prefix + entry.name
        if entry.is_dir(follow_symlinks=False):
            _collect_files(root, rel + "/", os.path.join(current, entry.name), output, scan, max_scanned_files)
            continue
        if not entry.is_file(follow_symlinks=False):
            continue
        if scan["scannedFiles"] >= max_scanned_files:
            scan["scanTruncated"] = True
            return
        scan["scannedFiles"] += 1
        output.append(rel)


_PY_PATTERNS = [
    re.compile(_JS_LINE_START + _JS_WS + r"*(?:async" + _JS_WS + r"+)?def" + _JS_WS + r"+([A-Za-z_][A-Za-z0-9_]*)", re.ASCII),
    re.compile(_JS_LINE_START + _JS_WS + r"*class" + _JS_WS + r"+([A-Za-z_][A-Za-z0-9_]*)", re.ASCII),
]
_JS_PATTERNS = [
    re.compile(r"\b(?:class|function|interface|type|enum)" + _JS_WS + r"+([A-Za-z_$][A-Za-z0-9_$]*)", re.ASCII),
    re.compile(r"\b(?:const|let|var)" + _JS_WS + r"+([A-Za-z_$][A-Za-z0-9_$]*)" + _JS_WS + r"*=" + _JS_WS + r"*"
               r"(?:async" + _JS_WS + r"*)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)" + _JS_WS + r"*=>", re.ASCII),
    re.compile(r"\bexport" + _JS_WS + r"+(?:async" + _JS_WS + r"+)?function" + _JS_WS + r"+([A-Za-z_$][A-Za-z0-9_$]*)",
               re.ASCII),
]


def _extract_symbols(rel: str, text: str) -> list:
    ext = posixpath.splitext(posixpath.basename(rel))[1].lower()
    patterns = _PY_PATTERNS if ext == ".py" else _JS_PATTERNS
    symbols: list = []
    for pattern in patterns:
        for match in pattern.finditer(text):
            name = match.group(1)
            if name not in symbols:
                symbols.append(name)
            if len(symbols) >= MAX_SYMBOLS:
                return symbols
    return symbols


_TERM_SPLIT = re.compile(r"[^a-z0-9_$.\-]+")


def _task_terms(task: str) -> list:
    parts = _TERM_SPLIT.split(task.lower())
    kept = [term for term in parts if len(term) >= 3][:64]
    return list(dict.fromkeys(kept))


def _relevance(rel: str, symbols: list, terms: list) -> int:
    if not terms:
        return 1 if symbols else 0
    haystack = (rel + " " + " ".join(symbols)).lower()
    score = 1 if symbols else 0
    for term in terms:
        if term in haystack:
            score += 4 if term in rel.lower() else 2
    return score


def _render(entry: dict) -> str:
    symbols = entry["symbols"]
    return entry["path"] + ": " + ", ".join(symbols) if symbols else entry["path"]


# ---------------------------------------------------------------------------------------------------------------------
# Trajectory guard
# ---------------------------------------------------------------------------------------------------------------------

_OBSERVATION = frozenset(["smag-list", "smag-read", "smag-search"])
_MUTATION = frozenset(["smag-write-b64", "smag-replace-b64"])


def _first_token(command: str) -> str:
    return (_JS_WS_PLUS.split(command, maxsplit=1)[0] if command else "") or ""


def classify_action(command: Any) -> str:
    name = _first_token(js_trim(js_string(nullish(command, ""))))
    if name in _OBSERVATION:
        return "observation"
    if name in _MUTATION:
        return "mutation"
    if name == "smag-submit":
        return "terminal"
    return "other"


class HarnessTrajectoryGuard:
    def __init__(self, options: Any = UNDEFINED):
        if options is None:
            raise TypeError("Cannot destructure property of null (createHarnessTrajectoryGuard received null)")
        self._require = js_truthy(_arg(options, "requireObservationBeforeMutation", True))
        self._max_mutations = _arg(options, "maxMutations", 24)
        self.observations = 0
        self.mutations = 0
        self.post_mutation_observations = 0
        self.events: list = []

    def before_action(self, action: Any) -> str:
        command = js_trim(js_string(nullish(opt(action, "command"), "")))
        kind = classify_action(command)
        if kind == "mutation":
            if self._require and self.observations == 0:
                raise HarnessGuardError("harness guard: repository observation is required before mutation")
            if self.mutations >= js_num(self._max_mutations):
                raise HarnessGuardError("harness guard: mutation limit exceeded")
        if kind == "terminal" and self.mutations > 0 and self.post_mutation_observations == 0:
            raise HarnessGuardError("harness guard: post-mutation observation is required before submit")
        self.events.append({"kind": kind, "command": _first_token(command)})
        return kind

    def after_action(self, action: Any, result: Any) -> None:
        kind = classify_action(js_trim(js_string(nullish(opt(action, "command"), ""))))
        ok_not_false = opt(result, "ok") is not False
        if kind == "observation" and ok_not_false:
            self.observations += 1
            if self.mutations > 0:
                self.post_mutation_observations += 1
        if kind == "mutation" and ok_not_false:
            self.mutations += 1
            self.post_mutation_observations = 0

    def snapshot(self) -> dict:
        return {
            "observations": self.observations,
            "mutations": self.mutations,
            "postMutationObservations": self.post_mutation_observations,
            "events": [dict(event) for event in self.events],
        }


def create_harness_trajectory_guard(options: Any = UNDEFINED) -> HarnessTrajectoryGuard:
    return HarnessTrajectoryGuard(options)
