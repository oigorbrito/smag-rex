# ADR-0033: Codex and OpenCode executor invocation

Status: accepted for the scope below. Not verified: a real Codex or OpenCode run (G2, UNKNOWN_EXTERNAL; neither CLI is
installed here and a run needs credentials). The executor is invoked against stub executables only.

## Context

ADR-0017 and ADR-0018 ported the Codex and OpenCode probes, the isolation provider and the runtime task-payload rebuild,
and recorded that the source's `buildExecutorRuntime` (`codex` and `opencode` cases in `smag-core.mjs`) and the process
invocation were not ported. Without them no code path launches `codex exec` or `opencode run`.

## Decision

- `src/smag_rex/executor_runtime.py` ports `buildExecutorRuntime` for `codex` and `opencode` only. Other executors
  (`mini-swe`, `swe-agent`, `agy`, the generic default) raise `ValueError`. `smag-native` stays unavailable, as in source.
- `build_process_executor_adapter` wraps the runtime in the existing `ProcessExecutorAdapter` (ADR-0005 contract) and runs
  it through `process_runner.run_process` with the source's minimal environment policy.
- `executor_contract.Signal` gained `on_abort(callback)`. The process runner registers its kill through it, as it does with
  an `AbortSignal`. Before this change, every `execute` that reached the default run failed with `AttributeError`, because
  `execute` always supplies a contract signal. The test that exposed it is `tests/test_executor_invocation.py`.

## Evidence

- `tests/fixtures/executor_runtime_parity.json` (9 rows), generated from the donor's `buildExecutorRuntime` by
  `tests/fixtures/executor_runtime_generators/gen-executor-runtime.mjs` on Node 24. `tests/test_executor_runtime_parity.py`
  compares the port with every row and checks that the unported executors are refused.
- `tests/test_executor_invocation.py` (4 tests) runs the adapter against `tests/fixtures/executor_stubs/argv-ok/` (prints
  each argument, `SMAG_TASK` and `SMAG_MAX_TURNS`), `nonzero/` and a missing binary. Assertions: the argument list
  `["exec", task]` (Codex) and `["run", task]` (OpenCode); the environment carries the task; a non-zero exit and a missing
  binary are `FAILED`, not `PASS`.
- Mutations on a scratch copy, each detected: Codex verb changed to `run` (7 failures); empty task treated as a task
  (1 failure).

## Decisions and divergences

- JavaScript truthiness: an empty task is not a task (`args` is `["exec"]`, no `SMAG_TASK`). `command` uses `??`, so `""`
  is kept.
- `executorVersion` is omitted when absent, matching `JSON` dropping an `undefined` value.
- Bare command names are not resolved through `PATH` by the default run. Callers pass an absolute command or resolve it
  first (`startup_readiness.resolve_executable`). Not verified against a real installation.

## Not done in this step

- Not connected to `mission_runner` or to any entry point. The hook exists: `supervise` takes an `executorAdapter` option,
  and `mission_runner` passes its options through. A run through supervise has not been executed.
- `mini-swe`, `swe-agent` and `agy` runtime builders are not ported here. Their hosts exist from ADR-0007 and ADR-0008.
- No real Codex or OpenCode execution and no provider credentials. Those remain UNKNOWN_EXTERNAL.
