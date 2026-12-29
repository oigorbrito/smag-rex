# ADR-0031: Mission state, validation and persistence

Status: accepted for the scripted parity scope below.

## Context

`smag-governance/src/mission-state.mjs` owns the mission record: its schema, status derivation, dependency
eligibility, the Work Unit transitions after a supervise result, reconciliation after an interrupted run, and the
atomic file save under `.smag/missions/`. Schema validation is strict: unknown keys are rejected at every level.

## Decision

`src/smag_rex/mission_state.py` ports the module. Validation keeps the source's check order, so the first failing check
decides the message. Persistence writes a temporary file, reads it back, validates it, and renames it over the target.
Time comes from an injected `clock` (D-MS-1). The fixture generator is
`tests/fixtures/mission_state_generators/gen-mission-state.mjs` with 66 scenarios (49 validation or creation cases and
17 transition sequences that write and reload files). The replay is `tests/test_mission_state_parity.py`.

Compared exactly, after normalizing ISO timestamps to `<ts>`: the validation outcome or message, every operation's value
and error, the mission after each operation, the files left in the missions directory, and the saved file content.

## Declared divergences

- **D-MS-1 clock.** The source reads `new Date()`. The port takes a clock. Both sides normalize every ISO timestamp to
  `<ts>`; the values are not compared.
- **D-MS-2 date validity.** The source uses `new Date(text).getTime()`, which V8 parses leniently. The port accepts
  the ISO-8601 forms used by the fixtures (date, or date-time with optional fraction and `Z` or offset). Non-ISO text
  that V8 accepts is rejected by the port. No fixture row depends on it.
- **D-MS-3 temporary name.** The source's random temporary name is not reproduced. The validate-then-rename sequence is.
- **D-MS-4 undefined in JSON.** `JSON.stringify` drops undefined object keys and writes undefined array items as
  `null`. The port does the same before writing.

## Verified behaviour (scenario evidence)

- Every rejection message in the validation order, including the first-failing-check rule for mixed errors.
- A `RUNNING` Work Unit found on load becomes `RECONCILIATION_REQUIRED`, and the mission saves that change.
- Status precedence: `FAILED` over reconciliation, pending approval, blocked, running, pending, completed.
- A blocked unit stops eligibility unless `continueOnBlock` is set; then the mission completes with blockers.
- A dependency that has not passed keeps its unit ineligible.
- Mission ids with `/` or `\` are refused before any file access.
- Save leaves no temporary file behind.

## Mutation checks (scratch copies, removed afterwards)

| Mutation | Result |
| --- | --- |
| M1 PASS attempts check removed | detected |
| M2 failed/blocked precedence swapped | detected |
| M3 blocker gate ignores `continueOnBlock` | detected |
| M4 temporary file left behind | detected |
| M5 running unit not reconciled on load | detected |
| M6 dependency gate ignores PASS | survived, then detected after adding a row with an unpassed dependency under `continueOnBlock` |

## Verification

- `make verify` → 376 tests, `OK (skipped=1)`, including the 4 mission-state tests.
- The real `save_mission` is exercised with the filesystem; a crash between write and rename is not simulated.

## Consequences

- Closes the state part of the mission layer in G1. The runner is ADR-0032.
- Source defect preserved and reported (see ADR-0032, D-MR-1).
