# ADR-0018: Port the OpenCode probe and the runtime task-payload rebuild

Status: accepted for the parts that run here. Not verified: a real OpenCode run (G2, UNKNOWN_EXTERNAL; the OpenCode CLI
is not installed in this container).

## Scope

- `executor-discovery.mjs`, OpenCode entry (`probeExternalExecutor`) — ported as `probe_external_executor` in
  `src/smag_rex/executor_discovery.py`. It shares one implementation with the Codex probe (`probe_version_executor`), which
  keeps the source's reason text per entry ("codex ..." / "external executor ...").
- `runtime-rebuild.mjs` (`rebuildRuntimeTaskPayload`, `validateRuntimeTaskPayloadTransition`) — ported as
  `src/smag_rex/runtime_rebuild.py`. It supports codex and opencode.
- Not ported in this step: the OpenCode process invocation through `process.mjs` (Windows `.CMD`/`.PS1` resolution), the
  readiness barrier in `startup-readiness.mjs` (depends on `process.mjs`), and the `run` argument in `smag-core.mjs`
  (inside the runtime builder).

## Evidence

- `tests/fixtures/runtime_rebuild_parity.json` (23 rows): 9 rebuild inputs (accepted, blank task, unknown executor,
  blank command, non-string args, non-string env values, env as array, null runtime); 14 transition checks (pass; executor
  or command changed; args not the trusted mapping; timeout, sandbox and an added governance field changed; a type change
  `true`→`1` and `1000`→`"1000"`; another env key changed or added; `SMAG_TASK` mismatch; invalid before or task).
- `tests/fixtures/executor_discovery_opencode_parity.json` (3 rows): ready, non-zero exit, missing, run through `PATH`
  against stub executables.
- `tests/test_opencode_parity.py` (3 tests, plus the Codex probe tests still green: 7 tests total).
- Mutations, each detected: boolean distinct from number removed (2 failures); `args` mapping check removed (1); task
  environment equality check removed (1).

## Decisions

- The JavaScript `isDeepStrictEqual` semantics are reproduced explicitly in `strict_equal`: a boolean is never equal to a
  number, and a number is never equal to a string. Python's `==` would accept `True == 1`, so the port does not use it for
  these fields. This is the one place where a naive port is wrong in a security-relevant way: a type change could slip
  past the authority check.
- Both `probe_codex` and the OpenCode probe share one implementation. The only difference is the reason prefix, so the
  behaviour cannot drift between the two entries.

## Limits

- The probe proves discovery logic against stub executables, not that OpenCode runs a task.
- The rebuild is pure: it validates the payload transition, not the process that later executes it.
