# Audit — executor contract and the modules ported before it

Date: 2026-12-28. Source: `oigorbrito/smag` at `90a8a4b` (default branch `smag-roadmap-validation`).
Method: last-change dates from `git log`, consumer grep, running the source tests, and reading the
contract document against the code. No document claim was ported as fact.

## Currency of ported sources

| Module | Last source change | Status | Evidence |
|---|---|---|---|
| executor-routing-policy | 2026-09-21 (opt-in for donor routing) | Current | Fixture generated from the file at HEAD, which includes the change |
| executor-fallback | 2026-09-04 | Current | No later change |
| secret-redaction | 2026-09-04 | Current | No later change |
| path-policy | 2026-09-21 (precompiled matchers) | Current | Fixture generated from HEAD, which includes the refactor |
| executor-contract | 2026-09-18 | Code current; document partly stale | See below |

## executor-contract.mjs

- Code: methods (`prepare`, `build`, `readiness`, `execute`, `subscribe`, `cancel`, `dispose`), outcome
  statuses (`PASS`, `FAILED`, `TIMEOUT`, `CANCELLED`) and readiness statuses match
  `docs/architecture/SMAG-EXECUTOR-CONTRACT-V1.md`.
- Consumers still import it (`mini-swe`, `openhands`, `swe-agent` runtime adapters, `smag-core`).
- Its tests pass today: 9/9 in `executor-contract` and `executor-replaceability-regression`.
- Full package suite: 773 of 775 pass. The two failures (`doctor` Node/git check and a GitHub App
  JWT test) are not in the contract; not investigated further.

## Stale or unverified claims in SMAG-EXECUTOR-CONTRACT-V1.md

1. **`smag-native`.** The document says it "remains ... a development fallback where configured".
   Commits on 2026-09-21 (`remove smag-native product runtime path`, `remove smag-native product config
   surface`) changed this. The code now throws `executor "smag-native" is experimental-only and
   unavailable in the SMAG product runtime`. **Stale.**
2. **Conformance evidence (578 tests, 576 pass, 2 skipped).** Dated 2026-09-18, on branch
   `feature/smag-native-executor`, Windows only. Not reproduced here. **Unverified for the current revision.**
3. **Cline donor.** Described as a candidate not imported. No `cline` reference exists in `src/`. Consistent,
   but the document should say the donor is absent, not only "not executed".
4. **Codex and OpenCode use the process adapter.** `createProcessExecutorAdapter` is referenced in
   `smag-core.mjs`. Consistent with the code; the Codex/OpenCode CLIs were not run here.

## Defect found while porting (preserved, not fixed)

`ProcessExecutorAdapter.execute` gives `run` the caller's `signal` when one is supplied, but
`cancel()` aborts an internal controller. Probe (run against the original module):
`cancel()` called from inside `run` leaves `signal.aborted === false`. A run that honours its signal is
not stopped. The final status is still `CANCELLED` only because `run` returns that. The port reproduces
this and `tests/test_executor_contract_parity.py::CancelDefectTests` records it. A fix belongs in the
source repository, decided separately.

## Decision

Port the contract using the code, not the document, as the source of truth. Mark the document as
stale for `smag-native` and unverified for its test counts until the source repository updates it.
