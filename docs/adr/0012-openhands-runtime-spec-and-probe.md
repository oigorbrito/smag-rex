# ADR-0012: Port the OpenHands runtime pins and probes

Status: accepted for the ported modules. Real OpenHands packages are NOT installed here, so the probes are tested
against stub executables only.

## Scope

`smag-governance/src/openhands-runtime-spec.mjs` (pins, interpreter resolution, minimum Python) and
`openhands-runtime-probe.mjs` (package versions, runtime imports, assert-ready, qualification manifest).

## Decisions

- The port uses `subprocess.run` with the same interpreter command and `-c` code strings as the source.
- Spawn failures are reported with the Node-style text `spawnSync <command> ENOENT` (or EACCES, ETIMEDOUT), so the
  recorded outcomes match. The text is a compatibility choice; the cause is the same.
- The managed venv is under each repository's own root. The fixture compares paths relative to the root (smag and
  smag-rex differ in location by design).

## Evidence

- 37 recorded scenarios; 7 tests pass. The probe tests run real child processes: stub executables in
  `tests/fixtures/openhands_runtime/` print the expected JSON or fail on purpose.
- Mutations (scratch copies), each detected: the minimum Python comparison (`>=` to `>`), the package version match,
  the manifest fingerprint check.

## Limits

- No OpenHands package is installed here, so `packages-match` and `imports-ok` are stub outputs, not a real probe result.
  The real qualification needs a Python 3.12+ environment with the pinned packages.
- Windows paths are only computed, not exercised.
