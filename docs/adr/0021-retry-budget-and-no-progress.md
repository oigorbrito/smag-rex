# ADR-0021: Port the retry budget, the budget gate, and the no-progress detector

Status: accepted. These are pure decision functions; they are verified by recordings from the source. They are not yet
wired into a supervised run (the CLI supervisor is not ported), so no end-to-end governed run is verified here.

## Scope

- `retry-budget.mjs`: `evaluateBudget`, `buildBudgetGate`, `runWithRetry` → `src/smag_rex/retry_budget.py`.
- `no-progress.mjs`: `evaluateNoProgress`, `buildProgressFingerprint` → `src/smag_rex/no_progress.py`.

This is the budget that `executor_fallback.py` consults (`budget.status == "EXCEEDED"`). Until this port, the fallback
parity used a stub budget. The fallback still does not call this module; the wiring belongs to the supervisor port.

## Evidence

- `tests/fixtures/retry_budget_pure_parity.json` (87 rows): 28 budget evaluations, 27 budget gates, 15 no-progress
  evaluations, 17 fingerprints (including UTF-16 key order, number formatting, NaN/Infinity, negative zero, a cycle).
- `tests/fixtures/retry_budget_retry_parity.json` (33 scripted runs): the scripted clock is compared by call count and
  order, so the port must read the clock at the same points as the source.
- `tests/test_retry_budget_parity.py` (9 tests), including two direct tests for cases JSON cannot carry (a float that is
  an integer, `2.0`; the source treats it as a safe integer).
- Mutations, each detected: `toFixed` replaced by half-even rounding (3 failures); budget truthiness `if (opts.budget)`
  replaced by Python truthiness (1); UTF-16 key sort replaced by code-point sort (1); streak reset on CONTINUE removed
  (2); float-integer safe check removed (2, after the direct test was added; without it the mutation was not detected,
  because JSON writes `2.0` as `2`); a falsy credit state treated as the default (2).

## Divergences and decisions

- `toFixed(4)`: JavaScript rounds an exact binary tie up. `$0.03125` appears as `$0.0313`. `%.4f` would print `$0.0312`.
  The port uses `ROUND_HALF_UP`, recorded in the fixture.
- `??` versus `null`: `providerCreditState: null` is invalid (the default applies only to undefined); `maxAttempts: null`
  takes the default 1. Both are in the fixture.
- `if (opts.budget)`: `{}` is truthy in JavaScript, so the clock is read for the budget check. The port tests `is not
  None`, and the clock-call count in the fixture catches a regression.
- The fingerprint function is called synchronously. A promise returned by it is not awaited; the detector then reports an
  invalid fingerprint, as the source does.
- `Math.max(0, NaN)` is NaN. The port keeps NaN.

## Limits

- A string with an unpaired surrogate is encoded by Python's `json.dumps`, which differs from `JSON.stringify`. Not in the
  fixtures.
- A non-object supervise result (for example `undefined`) raises in both languages but with different messages; not
  recorded.
- Date.now is not compared; the port's default clock is `time.time`, and the fixtures always inject a clock.
