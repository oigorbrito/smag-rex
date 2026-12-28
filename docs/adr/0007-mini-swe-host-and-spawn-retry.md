# ADR-0007: Port the mini-SWE host; retry after a spawn failure

Status: accepted (protocol verified with a simulator; real mini-swe-agent run NOT verified)

## Context

`smag-governance/src/mini-swe-process-bridge.mjs` is the host that drives the Python bridge (`mini_swe_bridge.py`) over
a line-delimited JSON protocol. The Python bridge imports `minisweagent`, which is not installed in this environment, so
a real end-to-end run cannot be executed here.

Probe on the JavaScript original, with a missing interpreter: the first readiness call fails with ENOENT. A second call,
made after the interpreter was installed, returns the same ENOENT at once and never spawns. The failed state stays
cached until `dispose()`. The fixture records this (`spawn-failure-then-interpreter-appears`).

## Options considered

1. **Preserve the cached failure.** Exact parity; an operator who installs the interpreter must recreate the bridge.
2. **Clear the failed state, so the next call spawns again.** Recovery works without recreating the host.
3. **Retry automatically with backoff.** More behaviour than the evidence supports; not needed to close the defect.

## Decision

Option 2, recorded as a declared divergence (`divergence` field in the fixture). The port resets the readiness state
on spawn failure. The source value stays in the fixture as evidence.

## Evidence

- The divergence test (`test_spawn_failure_then_interpreter_appears_follows_declared_divergence`) checks the port's
  second attempt resolves READY, and that the fixture still records the source's rejection.
- Mutation reproducing the cached failure (scratch copy): the divergence test fails.
- Mutations removing the sensitive environment filter and the model-config secret check each fail one dedicated test.
- Protocol coverage: readiness, run success, action round-trip, action failure, run error, protocol text, stderr
  observation, cancel and abort during a run. All 15 scenarios pass in `tests/test_mini_swe_host_parity.py`.
- Real bridge reference: `tests/fixtures/mini_swe_bridge_reference.py` (sha256 prefix `4a9009535e01b903`, copied from
  `smag-governance/src/mini_swe_bridge.py`). The library-missing path returns `BRIDGE_ERROR` as the host expects.

## Limits, stated plainly

- NOT verified: a real mini-swe-agent run, the agent's behaviour, and its cost reporting. These need the package and a model.
- Partially observed: an action request with no active run is answered with an error, but the host emits no event in
  that case, so the fixture records readiness only.
- A race (result written just before the bridge exits) was measured over 200 runs; no result was lost. The port waits
  for stream end-of-file before handling exit, which removes the ordering dependency; this is not a confirmed defect.
- Difference by design: if writing an action result fails after the action succeeded, the port raises it in its own task
  and does not report it as an action failure. The source reports it as one.
- Windows is not covered.
