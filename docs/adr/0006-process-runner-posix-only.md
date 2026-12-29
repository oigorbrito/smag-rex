# ADR-0006: Port the process runner on POSIX first

Status: accepted (POSIX path only; Windows path not ported)

## Context

Every process bridge (mini-SWE, SWE-agent, OpenHands probe, native executors, doctor probes) spawns children through
`smag-governance/src/process.mjs`. Porting bridges before the runner would duplicate its timeout, cancel and redaction
logic in each bridge. The source runner has a Windows branch (`npm.cmd`, PowerShell shims, `taskkill`) that cannot be
exercised from this Linux environment.

## Options considered

1. **Port the whole runner, including Windows.** Complete, but the Windows branch would ship with no execution evidence.
2. **Port the POSIX path only, with parity fixtures from real `sh` processes.** Smaller and fully executable here.
3. **Port nothing; port each bridge with its own spawn code.** Duplicates the risky logic three or four times.

## Decision

Option 2. `src/smag_rex/process_runner.py` implements the POSIX path. Ten scenarios (success, non-zero exit, missing
command, timeout, cancel, minimal and explicit environment, redaction, two invalid policies) are recorded from the
JavaScript original on real `sh` and replayed by `tests/test_process_runner_parity.py`.

## Evidence

- Parity: 11 tests pass against the fixture recorded from `process.mjs` on Node 24.
- Behaviour: a 30-second child is killed within 5 seconds on timeout.
- Mutations (scratch copies): removing redaction, removing the process-group kill, and passing the full parent
  environment each fail one dedicated test.

## Consequences

- Windows is `UNVERIFIED`, not `PASS`. Any Windows use requires a port plus execution on Windows.
- The event order between stdout and stderr is not part of the contract; the comparison is weaker there by design.
- The bridges (mini-SWE, SWE-agent, OpenHands) are still not ported. They depend on this runner and on executables that are
  not installed here, so their validation remains open under G1 and G2.
