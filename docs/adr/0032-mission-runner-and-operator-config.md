# ADR-0032: Mission runner and operator supervision config

Status: accepted for the scripted parity scope below. One source defect is preserved for parity and reported upstream.

## Context

`mission-runner.mjs` runs one Work Unit (`runMissionStep`) or a bounded sequence (`runMissionUntilStop`): deliberation,
optional planning, capability resolution, dispatch authority, supervise (with or without bounded retry and REPLAN),
retry history, and the result record. `operator-supervision.mjs` reads `.smag/config.json` and normalizes the operator's
`supervision.retry` block.

## Decision

`src/smag_rex/mission_runner.py` and `src/smag_rex/operator_supervision.py` port the two modules over ADR-0028 (supervise),
ADR-0029 (retry and REPLAN) and ADR-0031 (mission state). The fixture generator is
`tests/fixtures/mission_runner_generators/gen-mission-runner.mjs` with 40 scenarios. Scripted collaborators (supervise,
deliberator, planner, REPLAN, capability resolver) run in both languages. The replay is
`tests/test_mission_runner_parity.py`.

Compared exactly, after normalization: the returned value or error message, every call each collaborator received
(including the option keys passed to supervise), the files in the missions directory, and the saved file content.

## Declared divergences

- **D-MR-1 source defect (preserved).** `runMissionStep` assigns `wu.result` (SKIP) and `wu.warnings` (WARN, REFRAME,
  blocked paths) to the Work Unit after `recordWorkUnitResult` has saved the mission. `validateMission` rejects those
  keys, so the next save in the same run throws `Unknown schema key in Work Unit: result|warnings`. The fixture records
  this for the two-unit cases (`until-skip-then-next-throws`, `until-warn-then-next-throws`). The port reproduces it.
  It is not fixed silently. Upstream report pending (see Consequences).
- **D-MR-2 cloning.** `structuredClone` rejects functions and symbols; the port's clone does not. The fixtures use
  JSON-like planner values only.
- **D-MR-3 error text.** `error.message || String(error)`. Python exceptions have no `.message`; the port uses
  `str(error)`, falling back to the class name when that is empty.
- **D-MR-4 numeric option.** `maxWorkUnits` is compared as a number. Non-numeric values are not coerced.
- **D-MR-5 timestamps.** `new Date().toISOString()` is replaced by the injected clock (D-MS-1).
- **D-MR-6 measured time.** Retry elapsed fields (`elapsedMs*`) are excluded on both sides. They are wall-clock values.
- **D-MR-7 frozen-write text.** The message for a refused write to the frozen planning input differs between V8 and
  CPython. Both sides replace it with `FROZEN_WRITE` (the same declaration as D-SR-4 in ADR-0029).
- **D-OS-1 config parse errors.** A malformed `.smag/config.json` reports the parser's own text after the prefix
  `mission supervision config load failed:`. Only the prefix is a contract; no fixture row covers malformed JSON.

## Defects found by parity and fixed in the port

These are port defects (the source is correct). Each was reproduced by the fixture before the fix.

1. `dispatch` budget gate: `resolve_budget_gate` (ADR-0022) handled only `None`. The source uses `!budget`, so an
   `undefined` budget raised `TypeError`, and `0`, `""` or `false` were treated as objects. Fixed in
   `supervisor_decisions.py` to match the source. This affected every mission step without a budget.
2. REPLAN planning input: copying a frozen progress state with `copy.deepcopy` rebuilt it through `__setitem__`, which
   the frozen view refuses, so every REPLAN attempt failed with `Cannot modify a frozen object`. Fixed with a plain
   recursive clone (the equivalent of `structuredClone`).

## Mutation checks (scratch copies, removed afterwards)

| Mutation | Result |
| --- | --- |
| M1 runtime change from planner not forwarded | detected |
| M2 retry history not persisted | detected |
| M3 extra attempts not counted | detected |
| M4 `until` ignores FAILED stop | survived; detected after adding `until-failed-with-continue-stops` |
| M5 deepcopy-style clone regression | detected |
| M6 SKIP default reason changed | survived; detected after adding `step-skip-default-reason` |
| M7 `maxWorkUnits` default changed | detected |
| M8 budget fallback to options dropped | survived; detected after adding `step-options-budget-exhausted-blocks` |
| M9 planning input not frozen | survived; detected after adding `replan-planner-mutates-frozen-input` |
| M10 supervise receives `{}` instead of options | survived; detected after recording supervise option keys |

## Verification

- `make verify` → 376 tests, `OK (skipped=1)`. Harness: `LOCAL_GAPS=1`, unchanged (licence OSPS-LE-03.01).
- `github-mission-intake.mjs` is not ported. It depends on the GitHub API and on `git remote get-url`. Its live behaviour
  is UNKNOWN_EXTERNAL until a network-backed run is recorded.
- The real executor, real planner and real REPLAN provider are not exercised here; the fixture uses scripted
  collaborators.

## Consequences

- Closes the runner and operator parts of the mission layer in G1. The release gate, benchmarks, smag-core and GitHub
  modules remain open.
- Upstream report for D-MR-1 (`mission-runner.mjs`): assign `wu.result` and `wu.warnings` before the save, or add them
  to the schema. Not sent; it is a report to file before archiving `smag`.
