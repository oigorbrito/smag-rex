# ADR-0029: Supervise retry, no-progress and bounded replan

Status: accepted for the scripted parity scope below.

## Context

`smag-governance/src/supervise-retry.mjs` layers bounded retry authority around the one-attempt supervisor
(ADR-0028). It adds the attempt budget, the no-progress detector and a REPLAN response. REPLAN lets a planner change
planning fields only. The trusted runtime rebuild (ADR-0018) may then regenerate a Codex or OpenCode task payload.

## Decision

`src/smag_rex/supervise_retry.py` ports `superviseWithRetry`. It calls the existing ports of `runWithRetry` (ADR-0021),
`buildProgressFingerprint` (ADR-0021) and `rebuildRuntimeTaskPayload` (ADR-0018). The parity fixture scripts the
supervise function and the planner. The clock is scripted, so `elapsedMs` is deterministic.
34 scenarios are recorded from the source in `tests/fixtures/supervise_retry_generators/` and replayed in
`tests/test_supervise_retry_parity.py`.

Compared exactly: the result (decision, reason, retry projection, attempts, replans and flags), the input each attempt
observed (attempt number, prior attempts, planned instructions, planning profile, runtime), and the calls the planner
received.

## Declared divergences

- **D-SR-1 structured clone.** `structuredClone` is approximated for plain data (dict, list, str, number, bool, null,
  undefined, cycles). Functions and non-plain objects raise, as in the source.
- **D-SR-2 deep freeze.** The source freezes the objects it hands to `replan` in place. The port hands over frozen
  copies that raise `TypeError` on mutation. The observable effect is the same: the planner's write fails and the run
  becomes `replanFailed`.
- **D-SR-3 key order.** JavaScript orders integer-like keys first. Replan change keys are planning field names, so
  insertion order is kept.
- **D-SR-4 engine message.** The text of a write to a frozen object is engine-specific (V8 vs CPython). The replay
  normalizes that message only (`normalize_engine_message`). The fact is compared: the planner fails and the run
  becomes `BLOCKED` with the replan-failed reason.

## Contract alignment found by this port

- `runtime_rebuild.strict_equal` treated `undefined` as unequal to `undefined`. JavaScript `isDeepStrictEqual`
  says they are equal, and a missing key differs from an undefined value. The fix adds the `UNDEFINED` case and keeps
  "absent" distinct. Existing runtime-rebuild and OpenCode parity tests still pass.
- The attempt projection keeps `finalDecision` and `reason` as `null` when absent (`?? null` in the source). The
  retry projection keeps them absent (no `??` in the source). The port reproduces both.

## Mutation checks (scratch copies, removed afterwards)

| Mutation | Result |
| --- | --- |
| M1 drop the "did not change the plan" check | detected |
| M2 authority-field check disabled | detected |
| M3 replan limit off by one | detected |
| M4 `replans` dropped from the projection | detected |
| M5 runtime rebuild skipped | detected |
| M6 undefined equality reverted | detected |
| M7 deep freeze made an identity | detected |
| M8 fingerprint receives the raw input, not the planning view | **survived** at first (fixture gap: the fingerprint read only `plannedInstructions`, identical in both views). Fixed by making the fingerprint also read whether `runtime.env` exists, which the planning view removes. Now detected. |

## Verification

- Full suite: `make verify` → 366 tests, `OK (skipped=1)`. Harness: `LOCAL_GAPS=1`, unchanged (licence OSPS-LE-03.01).
- The retry port is parity-checked with scripted supervise and planner. The real supervise, real executors and the real
  planner (an LLM or a human) are not exercised here and are not verified.

## Consequences

- G1 items closed by this ADR: `supervise-retry.mjs`.
- Remaining G1 items: `supervisor-session.mjs`, mission state and runner, release gate, benchmarks, smag-core, GitHub
  modules, and the old-rex SWE-ReX runtime.
