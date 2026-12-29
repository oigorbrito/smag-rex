# ADR-0030: Supervisor session lifecycle

Status: accepted for the scripted parity scope below.

## Context

`smag-governance/src/supervisor-session.mjs` owns the lifecycle that wraps one supervisor run: `CREATED → BUILDING →
STARTING → READY → RUNNING → COMPLETED` (or `FAILED`). Build validates the definition (ADR-0022), prepares and checks
the executor adapter, and runs an optional readiness probe. Run calls the supervisor, applies the completion decision
(ADR-0022) and records every lifecycle, executor-start and process event.

## Decision

`src/smag_rex/supervisor_session.py` ports the session. It uses the existing `validate_supervisor_definition` and
`apply_supervisor_completion_decision` (both in `supervisor_decisions.py`), and the default `supervise` (ADR-0028).
The fixture scripts the supervise function, the adapter, the probe and the observers in both languages
(`tests/fixtures/supervisor_session_generators/gen-supervisor-session.mjs`, 26 scenarios). The replay is
`tests/test_supervisor_session_parity.py`.

Compared exactly, after removing undefined values and every `at` timestamp: the outcome and state of each action,
the final state, the lifecycle snapshot, observer calls, adapter calls, supervise calls and upstream callback calls.

## Declared divergences

- **D-SS-1 timestamps.** Every lifecycle event carries `at` (wall clock). The fixture strips it. Ordering and content
  are compared.
- **D-SS-2 platform.** Definition validation is the POSIX environment check (ADR-0006). The source's `platform`
  option is not represented; the fixtures are recorded for Linux.
- **D-SS-3 errors.** A non-Error throw is reported through `str(error)`. Both sides compare the message.

## Verified behaviour (scenario evidence)

- A readiness probe returning `false`, or `{ok:false}`, blocks with the probe's reason, or `readiness probe failed`.
- An adapter readiness without a status reports `executor readiness is undefined`.
- A `PASS` without material changes or acceptance evidence becomes `UNSATISFIED` (completion contract).
- An observer that throws does not change the lifecycle or the outcome.
- A `run` before `READY` is refused before the supervisor is called.
- An upstream start callback that throws fails the run; an upstream process callback that throws is swallowed.

## Mutation checks (scratch copies, removed afterwards)

| Mutation | Result |
| --- | --- |
| M1 completion decision not applied | detected |
| M2 observer exception not swallowed | detected |
| M3 validation error not converted to `SupervisorSessionBuildError` | detected |
| M4 `readiness === false` check removed | detected |
| M5 readiness reason fallback removed | detected |
| M6 upstream start callback not forwarded | detected |

## Verification

- `make verify` → 370 tests, `OK (skipped=1)`. Harness: `LOCAL_GAPS=1`, unchanged (licence OSPS-LE-03.01).
- The session is parity-checked with scripted supervise, adapter, probe and observers. The real executor adapters
  (ADR-0015, ADR-0016, ADR-0017) and real readiness probes (ADR-0020) are covered by their own ports and are not
  exercised through this session here.

## Consequences

- G1 item closed by this ADR: `supervisor-session.mjs`.
- Remaining G1 items: mission state and runner, release gate, benchmarks, smag-core, GitHub modules, and the old-rex
  SWE-ReX runtime.
