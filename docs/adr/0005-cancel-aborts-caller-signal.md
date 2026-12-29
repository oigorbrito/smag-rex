# ADR-0005: `cancel()` aborts the caller-supplied signal

Status: accepted

## Context

In `smag-governance/src/executor-contract.mjs`, `execute()` passes `input.signal ?? controller.signal` to `run`,
but `cancel()` only aborts the internal `controller`. When a caller supplies its own signal, `run` never sees the
abort. Probe on the JavaScript original: `runSignalAborted: false` after `cancel("stop")`
(`tests/fixtures/executor_contract_parity.json`, `cancelDefectProbe`).

Consequence: a run that honours its signal keeps running after the caller cancels it. This is a governance gap,
because cancellation is the mechanism that stops an executor.

## Options considered

1. **Preserve the source behaviour.** Exact parity, but the port carries a known bypass of cancellation.
2. **Fix only in the source.** Correct, but the source repository is being archived; the fix would have to be
   redone in smag-rex anyway.
3. **Fix in the port and record a declared divergence.** Behaviour changes only in the case the source gets wrong.
   The source value stays in the fixture for evidence.

## Decision

Option 3. `cancel_active` also aborts the caller's signal when it exposes `abort()`. The divergence is recorded in
the fixture (`divergence` field) and tested in `CancelCallerSignalTests`. The source repository is not changed by
this decision; the defect is reported there as well.

## Evidence

- Red first: `CancelCallerSignalTests` failed with `runSignalAborted` False before the fix.
- After the fix: `tests/test_executor_contract_parity.py` passes (7 tests).
- Mutation (fix removed in a scratch copy): both cancel tests fail.

## Consequences

- The port intentionally differs from the source for caller-supplied signals only. Any future change to that
  behaviour must update the fixture divergence and this ADR together.
- Limit: the check covers signals exposing `abort()`. A caller signal of another shape is not aborted; this is
  documented, not handled.
