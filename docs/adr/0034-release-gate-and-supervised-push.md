# ADR-0034: Release gate and supervised push

Status: accepted for the scope below. Pure logic only: no entry point or production caller uses these modules yet
(the `smag.mjs` CLI is a GAP in G1). A real push to a remote is not run (UNKNOWN_EXTERNAL: needs a remote and credentials).

## Context

`docs/audits/migration-gate-status.md` (G1) listed the release gate as GAP. `supervised-push.mjs` governs the remote push
after a local PASS and was not referenced by any port module (found by the donor-versus-port review).

## Decision

- `src/smag_rex/release_gate.py` ports `evaluateReleaseGate` and `createReleaseControl` from `release-gate.mjs`. It decides
  PASS, BLOCKED or FAILED_CONFIGURATION over the nine release dimensions.
- `src/smag_rex/supervised_push.py` ports `supervisedPush` and `recordCIStatus` from `supervised-push.mjs`. The donor's
  async process runner becomes a synchronous injected callable with the same inputs (`command`, `args`, `cwd`) and the
  same result keys (`ok`, `stdout`, `stderr`).
- Percentages keep the donor's `toFixed(2)` rounding: ties go up, reproduced with `Decimal` half-up on the exact binary
  value (`(1/800*100)` gives 0.13, where Python's `round` gives 0.12).
- Optional control fields the donor leaves undefined are omitted, not set to None.

## Evidence

- `tests/fixtures/release_gate_parity.json` (15 rows) and `tests/fixtures/supervised_push_parity.json` (20 rows), generated
  on Node 24 by the generators in `tests/fixtures/release_gate_generators/` and `tests/fixtures/supervised_push_generators/`
  from the donor source. `tests/test_release_gate_parity.py` (2 tests) and `tests/test_supervised_push_parity.py` (3 tests).
- Mutations on scratch copies, each detected: removing the false-PASS check (1 failure in the release gate suite); removing
  the protected-branch refusal (3 failures in the push suite).
- `make verify`: 388 tests OK, skipped=1 (ADR-0009), LOCAL_GAPS=1 (licence, maintainer decision). Before this change: 383.
  `pyflakes src tests scripts`: clean.

## Divergences and not done

- The release gate's `evidenceClass` and `reason` are kept in the normalised control when given; the donor's undefined
  values are omitted, which is the same under JSON comparison.
- `supervised-push` is not wired to a CI fetcher or a GitHub client. `recordCIStatus` takes any callable, so a live check
  run is UNKNOWN_EXTERNAL.
- The donor's `release-gate` has no caller in the port, and neither does `supervisedPush`. Calling them from a mission flow
  is part of the CLI work (GAP).
