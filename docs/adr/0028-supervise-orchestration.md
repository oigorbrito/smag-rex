# ADR-0028: Supervise orchestration

Status: accepted for the scripted parity scope below. The real executor, acceptance and isolation runs are not verified.

## Context

`smag-governance/src/supervise.mjs` is the core that ties the gates together: policy shape, isolation, provenance,
filesystem baseline, approval, budget and risk, the staging copy, executor, audit, staging acceptance, mutation
adequacy, promotion approval, base-drift check, promotion, target acceptance and rollback, then the evidence package.
Until this ADR, every gate had its own port and parity fixture, but nothing composed them.

## Decision

`src/smag_rex/supervise.py` ports the flow step by step, in the source's order. Injected runners, executor adapter and
hooks replace the real processes, as in the source's own options. The fixture is recorded from the source with the
same injections (`tests/fixtures/supervise_generators/gen-supervise.mjs`, 34 scenarios) and replayed in
`tests/test_supervise_parity.py`.

Compared exactly: final decision, reason, every stage result, runtime projection, harness facts, the hook and runner
call sequences, the executor-start payload, and the target tree after the run (promotion and rollback).

## Declared divergences

- **D-SUP-1 provenance identity.** The source measures its own package and host. The port measures the smag-rex
  repository and the Python host (`collect_provenance_probes`). Provenance values differ by design and are excluded
  from parity.
- **D-SUP-1b harness hash manifest.** smag-rex has no `pyproject.toml`. The harness hash uses
  `policy/project-state.json` as the manifest. The hash label still says `pyproject.toml`, so it is not comparable
  with a source hash.
- **D-SUP-2 durable approval.** A grant binds the baseline hash. Baseline fingerprints differ by design (ADR-0002/0003),
  so durable approval is covered by the approval fixtures (ADR-0024), not here. Legacy approval is covered.
- **D-SUP-3 runners.** Acceptance and executor processes are scripted in the fixture. The default runner is
  `run_process` (ADR-0006 and later), which is not exercised by this fixture.
- **D-SUP-4 excluded fields.** `timings`, `provenance`, the absolute staging and target paths, `baselineIdentity`,
  and in the evidence package `provenance`, `reproductionManifest` and `totalDurationMs`.
- **D-SUP-5 base-drift sort order.** Inherited from ADR-0002/0003 (sorted entries, exec bit).

## Contract alignment found by this port

- `codex_isolation.create_codex_isolation_provider` exposed `prepare(requirement, runtime)`. The isolation gate, like
  the source (`provider.prepare({ requirement, runtime, context })`), calls `prepare` with one object. The Codex
  provider now takes the object. Its parity test was updated to the same contract. Before this change, a required
  Codex isolation run failed with a `TypeError` instead of the source's `BLOCKED_DEPENDENCY`.
- The source builds the `onExecutorStart` payload only when that hook is a function. A null runtime then throws
  inside the executor `try` (`RUNTIME_FAILED`), not before it (`INTERNAL_FAILURE`). The port follows the source.
- Failure reasons use JavaScript `||` (first truthy value). The port uses `_first_truthy`, not `is None`. Empty
  output therefore falls back to `kind` (`exit`), as the source does.

## Base-drift baseline extension

`base_drift.capture_filesystem_baseline(root, policy, faults)` accepts injected filesystem faults for the
`readdir`, `readlink` and `readFile` operations (`FilesystemFaultError`). Without `faults` the walk is unchanged.
Required faults make the run `BLOCKED`; faults on ignored paths make it `PARTIAL`.

## Evidence and mutation checks

- Full suite after the port: `make verify` → 362 tests, `OK (skipped=1)`. Harness: `LOCAL_GAPS=1`, unchanged
  (licence OSPS-LE-03.01, a user decision).
- Mutation checks on a scratch copy (scratchpad, removed afterwards). Results:
  - M1, no target rollback restore: **detected** (`target-acceptance-fails-rolls-back`).
  - M2a, drift check disabled: **detected** (`drift-before-promotion-*`, `drift-head-only-git`).
  - M3, `||` replaced by nullish in the reason chain: **detected** after adding
    `runner-nonzero-empty-output` and `staging-acceptance-empty-output`. Before those rows it survived: a fixture gap.
  - M2b, only the git `head` clause removed: **survives as an equivalent mutant**. For git baselines the fingerprint
    hashes the head (`git_baseline.py`: `payload = head + status + tracked + digest`), so the head clause is
    redundant. The `drift-head-only-git` row (an empty commit during the hook) is kept, because it asserts the
    observable behaviour and not the clause.

## Consequences

- The supervise flow is ported and parity-checked for scripted runs. The G1 gap "supervise core not ported" closes
  for the orchestration. Real executors, real acceptance processes and the durable approval path in the supervise
  flow stay unverified here (G2 and D-SUP-2).
- Remaining G1 items: `supervise-retry.mjs`, `supervisor-session.mjs`, mission state and runner, release gate,
  benchmarks, smag-core, GitHub modules, and the old-rex SWE-ReX runtime.
