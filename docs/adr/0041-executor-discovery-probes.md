# ADR-0041: Executor discovery probes and discovery entry point

Status: accepted for the scope below. Ports `executor-discovery.mjs` in full, except that the probes run real binaries
that this repository's tests replace with committed fakes. Running the real executors (codex, opencode, agy, mini-swe-agent,
sweagent) is UNKNOWN_EXTERNAL: the binaries are not installed here and no credentials are available.

## Context

ADR-0040 ported the selection that consumes discovered executors, but left the discovery itself as a GAP: the port had
only the Codex probe and the process runner. The donor's module has the entry point `discoverExecutors`, one probe per
executor, the version-line extractor and resolve/select. The mini-SWE and SWE-agent probes depend on the specs ported
in ADR-0038 and ADR-0037.

## Decision

`src/smag_rex/executor_discovery.py` ports all of it:

- `discover_executors(options)` with `only`, `includeExperimental`, `context`, `env` and `probeOverrides`.
- Probes: `probe_codex`, `probe_external_executor` (OpenCode), `probe_agy`, `probe_mini_swe`, `probe_swe_agent`,
  `probe_smag_native`.
- `run_probe` (donor `runProbe`) and `run_python_probe` (the donor's direct `execFile` for mini-SWE and SWE-agent, which
  does not use the Windows cmd shim).
- `resolve_executor`, `select_executor`, `extract_semantic_version_line`, `build_probe_invocation`.

Two divergences from the first version were found by the fixture and fixed:

1. A non-zero exit with no output must report `version: ""`, not `None`. The donor's `(stdout || stderr) ?? null` keeps
   the empty string.
2. A process killed by a signal has no numeric code in Node, so the donor reports it as not found. The port returned
   the negative return code and reported it as a non-zero exit.

## Evidence

- `tests/fixtures/executor_probes_parity.json`: 35 cases, produced by
  `tests/fixtures/executor_probes_generators/gen-executor-probes.mjs`. Each case runs the donor's `discoverExecutors` in
  a fresh Node 24 process with the case environment, so the module-level Python resolution sees the same environment.
- The binaries are committed fakes in `tests/fixtures/executor_probes/bin`: a POSIX shell script (`fake-cli`) behind
  symlinks named `codex`, `opencode`, `agy` and `fake-python`, and a non-executable file (for the EACCES path). The
  behaviour is set per case with `FAKE_STDOUT`, `FAKE_STDERR`, `FAKE_EXIT` and `FAKE_SIGNAL`.
- `tests/test_executor_probes_parity.py` (2 tests) runs the port against the same fakes and compares every entry.
- Cases cover: READY, INSTALLED (non-zero exit with output and without output), NOT_INSTALLED (missing binary, killed by
  signal, not executable, python missing, import failure), BLOCKED (version mismatch, no version line, empty expected
  version), INSTALLED (model missing, from env and from context), smag-native (key missing, key present, empty key
  falls through), `only: []`, unknown ids, and the experimental pool.
- Mutations on scratch copies, each detected by the parity test: the signal rule removed; the empty-output rule reverted
  to `or None`; the expected-version rule changed from `??` to `or`.
- `make verify`: 418 tests OK, skipped=1 (ADR-0009), LOCAL_GAPS=1 (licence). Before: 416. `pyflakes` clean.

## Differences kept on purpose

- Probes run one after another. The donor runs them in parallel with `Promise.all`. Results and their order match; the
  total time can be longer, up to 5 s per probe.
- `smag-native` reports `sys.executable` as its command. The donor reports `process.execPath`, the Node binary. The
  test does not compare this field.
- The donor fixes the mini-SWE and SWE-agent Python at module load. The port resolves it on every call, from the env it
  receives. The result is the same for a fixed environment.
- The `timeout` case (a probe that runs longer than 5 s) is not in the fixture: it would slow the suite by 5 s per case
  and the fake has no sleep mode. The code path is the same `TimeoutExpired` branch that the signal case exercises
  through the non-zero handling; it is not separately evidenced.

## Not done (GAP)

- Real executor runs (UNKNOWN_EXTERNAL). The fakes prove the classification logic, not that codex, opencode, agy,
  mini-swe-agent or sweagent start and answer.
- The CLI `main()` of `smag-core.mjs` (still GAP, see ADR-0040).
