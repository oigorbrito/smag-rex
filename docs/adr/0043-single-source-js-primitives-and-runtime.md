# ADR-0043: One definition for JavaScript value helpers and one runtime builder

Status: accepted.

## Context

Two donors are references, not sources to duplicate (ADR-0001). The port had drifted into duplicates of its own:
- `_nullish`/`_or`/`_truthy` were defined separately in twelve modules, each with slightly different semantics
  (`startup_readiness._or` used Python truthiness, which differs from JavaScript for 0 and NaN).
- `js_truthy` lived in `mini_swe_command_broker`, a mini-SWE module, and was imported by generic modules.
- `executor_runtime.py` had a partial `build_executor_runtime` and a `build_process_executor_adapter` that set provider
  and model to null. `smag_core.py` (ADR-0042) has the full donor builder.

## Decision

- `src/smag_rex/js_primitives.py` is the single definition of `is_nullish`, `nullish` (`??`), `nullish_chain`
  (variadic `??`), `js_truthy`, `js_or` and `js_or_chain` (`||`). It depends only on `js_undefined`, so it cannot form a cycle.
- All modules import these. `js_values` re-exports them. `mini_swe_command_broker` re-exports `js_truthy` for existing
  importers.
- `src/smag_rex/executor_runtime.py` is removed. Its tests use `smag_core.build_executor_runtime` and
  `smag_core.build_operational_executor_adapter`. The `smag-native` refusal is kept as its own test.

## Evidence

- `grep` for helper definitions outside `js_primitives.py`: 0 matches. One `build_executor_runtime` definition in `src/`.
- `make verify`: 434 tests OK, skipped=1 (ADR-0009), LOCAL_GAPS=1 (licence), `pyflakes` clean on `src tests scripts`.
- The fixture-backed runtime parity and invocation tests pass against the consolidated builder.

## Defect found while consolidating

`pyflakes` did not catch the first removal: `approval.py` imported `_nullish` from `provenance`, a cross-module import that
pyflakes does not resolve against the target. It surfaced as an `ImportError` when the test ran. The fix (import the canonical
`nullish`) is in place. Lesson: after removing a shared name, grep for importers; do not rely on the linter alone.

## Behaviour change

`startup_readiness._or` now uses JavaScript truthiness. For `0`, `NaN` and `""` it falls through like the donor's `||`.
The readiness parity tests pass with this change.
