# ADR-0027: Port the evidence package, reproduction manifest and executor harness

Status: accepted. Ports are exact except where the declared divergences below say otherwise.

## Scope

- `src/smagx/evidence_package.py` ← `evidence-package.mjs` (`buildEvidencePackage`)
- `src/smagx/reproduction_manifest.py` ← `reproduction-manifest.mjs`
- `src/smagx/executor_harness.py` ← `executor-harness.mjs` (`buildExecutorHarness`, trajectory guard)
- `src/smagx/js_values.py` and `src/smagx/js_undefined.py`: JavaScript value semantics (`?.`, `.`, `??`, truthiness,
  `String()`, UTF-16 sort, UTF-8 encoding). `UNDEFINED` moved to a leaf module so that `mini_swe_command_broker` can use
  it without an import cycle.

These three are the last supervisor dependencies that `supervise.mjs` reads for evidence and harness preparation. The
supervise loop itself is still not ported (see ARCHITECTURE.md).

## Evidence

- `tests/fixtures/evidence_package_parity.json`: 49 rows recorded from the source by
  `tests/fixtures/evidence_generators/`. Each row has the evidence outcome and the manifest outcome. 8 rows throw in
  the evidence package and 5 throw in the manifest. The rows cover every stage, nulls, missing values, dry runs,
  harness facts, and non-finite durations.
- `tests/fixtures/executor_harness_parity.json`: 37 harness scenarios (each materialises a file tree; 9 throw in the
  source) and 12 trajectory-guard sequences (exact error messages). Also 3000 sampled ICU collation pairs.
- `tests/fixtures/path_policy_null_parity.json`: 7 rows for null and non-array policy inputs.
- Test counts: 4 evidence/manifest tests, 7 harness tests, 5 path-policy null tests. Full suite: 356 tests, 1 skipped,
  `make verify` OK, harness `LOCAL_GAPS=1` (the licence gap, unchanged).

## Defects found in shipped code and corrected

1. `js_truthy(UNDEFINED)` returned `True` (`mini_swe_command_broker.py`). Found by the manifest's `harnessIdentity`
   row. Fixed; the other callers' tests still pass. Any caller that relied on the old value would have been wrong.
2. `path_policy.compile_path_policy({"allow": null})` raised `PolicyError`, but the source accepts it as `[]`
   (JavaScript `??`). Fixed; `tests/test_path_policy_null_parity.py` records the source outcome.
3. The manifest accepted a null result (`opt` instead of `member` on `workUnitId`, `baselineIdentity`, `evidenceRef`,
   `timings`, `finalDecision`). The source throws. Fixed.

## Declared divergences

- **D-PP-1** (path policy): the source throws for `compilePathPolicy(null)`. The port treats `None` as an empty
  policy. Both evaluate and is-ignored outcomes stay fail-closed under the port: evaluate returns default-deny, and an
  empty ignore list means the file is not ignored (it is checked). `capability_boundary.py` depends on `None` meaning
  "no policy", so the convention is kept on purpose.
- **D-HAR-1** (collation): the source orders directory entries with ICU `localeCompare`. The port reproduces ICU for
  printable ASCII only. The order table was measured against Node: all 3000 sampled ASCII pairs match, and the table
  itself is compared with Node in a test. A directory entry with a non-ASCII or control-character name raises
  `UnsupportedCollationError`. The source returns a result for those names, so this is a fail-closed divergence. The
  fixture row `non-ascii-filename-is-declared-divergence` records the source output.
- **D-HAR-2** (sync): `buildExecutorHarness` is synchronous. The source's awaits only wrap the filesystem calls.
- **D-EV-1** (unreachable invariant): `record()` throws when `PASS` is not executed. No stage can reach that state, so
  the check is ported for fidelity and has no test of its own. It is reported as unreachable, not as covered.

## Mutation evidence

Source-faithful mutations on scratch copies:

- Harness port (13 detected, 1 equivalent): reversed case tertiary, `build` not skipped, symbol cap 17, line start
  only at text start, non-array policy list not empty, positive-integer check disabled, guard `ok` truthy,
  post-mutation reset removed, mutation-limit off by one, `maxFileBytes` ignored, relevance base score removed,
  and the second reset scenario. The first run of the collect-truncation mutation survived and is **equivalent**
  (the loop checks `scanTruncated` on every entry), so it is not a test gap.
- Evidence/manifest port (5 detected, 1 equivalent): null stage treated as default, numeric-string duration
  accepted, `NOT_EXECUTED` mapping removed, `BLOCKED_DEPENDENCY`→`CODE_CONFIRMED` removed, manifest harness identity
  ignores the map. `claimId` optional (not `member`) survived and is **equivalent** for every null result, because the
  other `member` fields throw too. For non-null results `opt` and `member` agree.
- Path policy null (1 detected): rejecting `null` allow again.

Two survivors were real fixture gaps (the post-mutation reset scenario and the symbol-versus-plain-file ordering
scenario). Both were added and re-recorded from the source, and both mutations are now detected.

## Limits

- The ICU order is measured for ASCII. Non-ASCII and control-character names are rejected, not ordered.
- Evidence classes are taken from the input, as in the source. This port does not verify them.
- Real executor runs are still not performed (ADR-0001 G2); the harness is verified on file trees only.
