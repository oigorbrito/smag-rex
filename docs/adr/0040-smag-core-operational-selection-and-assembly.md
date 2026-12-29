# ADR-0040: smag-core operational selection, adapter assembly and exit codes

Status: accepted for the scope below. Partial port of `smag-core.mjs`. The CLI (`main()`, about 1300 lines) is not ported
and stays a GAP (G1). Real executor runs are UNKNOWN_EXTERNAL.

## Context

`smag-core.mjs` has three parts: the CLI `main()`, the operational selection and adapter assembly
(`resolveOperationalExecutorSelection`, `buildOperationalExecutorAdapter`), and the exit-code mapping. The assembly is
what turns a discovered executor into a runtime adapter for the mission flow. The port had the routing policy
(`executor_routing.py`), the adapters (ADR-0033 to ADR-0037) and runtime builders, but not the assembly or the selection
that connects them.

## Decision

- `src/smag_rex/smag_core.py` ports `exit_code_for`, `EXIT_CODES`, `resolve_operational_executor_selection`,
  `build_operational_executor_adapter`, and the two sanitisers `sanitize_mini_swe_model_config` and
  `sanitize_provider_environment_keys`.
- `src/smag_rex/executor_discovery.py` gains `resolve_executor` and `select_executor` (donor `executor-discovery.mjs`).
- `src/smag_rex/swe_agent_adapter.py` gains `swe_agent_host_bridge(options)`, the dict-options form of the donor's
  `createSweAgentProcessBridge` over `SweAgentHost` (ADR-0039 defaults).
- The factories are injected with the donor's names and receive its dict shape. Their defaults wrap the ported adapters.
- JavaScript `??` semantics: only null and undefined fall back. An empty version stays empty (`""`).

## Evidence

- `tests/fixtures/smag_core_parity.json` (37 rows) generated on Node 24 by
  `tests/fixtures/smag_core_generators/gen-smag-core.mjs` from the donor's `smag-core.mjs` and `executor-discovery.mjs`.
  The factories are recording fakes, so no process starts. The fixture covers the exit codes (11 decisions), executor lookup
  (4 cases), selection (4 cases), and adapter assembly for mini-SWE, SWE-agent, process executors, the refusal of
  `smag-native`, and the secret and key refusals.
- `tests/test_smag_core_parity.py` (4 tests). Recorded arguments are compared after removing callables; a key that is
  None on the port side and absent in the donor row is ignored, because JSON cannot tell null from undefined.
- Mutations on scratch copies, each detected: secret check removed (3 failures); the empty-version rule changed from `??`
  to `or` (1 failure).
- `make verify`: 416 tests OK, skipped=1 (ADR-0009), LOCAL_GAPS=1 (licence). Before: 412. `pyflakes` clean.

## Findings

- `executor_runtime.build_process_executor_adapter` sets `provider` and `model` to None, while the donor's process
  identity reads `runtime.provider` and `runtime.model`. The donor's `buildExecutorRuntime` returns neither for Codex or
  OpenCode (it returns `...metadata`, which holds only `executorName` and `executorVersion`), so the two paths give the same
  identity for every executor that reaches them. `build_operational_executor_adapter` follows the donor. The difference is
  real for a runtime that carries provider or model; no such path exists today.

## Not done (GAP)

- The CLI `main()` and its subcommands (`reproduce`, `doctor`, `init`, supervision, mission), about 1300 lines. It depends on
  config, doctor, GitHub task, retry budget, supervise and the supervisor session, all ported separately but not wired
  into a CLI.
- `discoverExecutors` and the per-executor probes (`probeCodex`, `probeExternalExecutor`, `probeAgy`, `probeMiniSwe`,
  `probeSweAgent`, `probeSmagNative`). They run the executor binaries; the port has the probe primitives (`run_probe`,
  `build_probe_invocation`), not the probes. Running them needs the binaries (UNKNOWN_EXTERNAL here).
- `readMiniSweDependencyFingerprint` and the other helpers used only by the CLI.
