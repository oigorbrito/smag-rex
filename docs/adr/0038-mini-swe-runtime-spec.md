# ADR-0038: mini-SWE runtime specification

Status: accepted for the scope below. The specification is data and selection logic. It does not install mini-swe-agent or
run it; a real mini-SWE-agent run is UNKNOWN_EXTERNAL (package, model and credentials not present here).

## Context

`mini-swe-runtime-spec.mjs` pins the mini-swe-agent package and version (2.4.6), lays out the managed runtime under
`.smag/runtime/mini-swe`, selects the Python for the bridge, and checks the Python minimum (3.10). The port had no
specification for mini-SWE: the bridge host (`mini_swe_host.py`) takes its Python as a parameter.

## Decision

- `src/smag_rex/mini_swe_runtime_spec.py` ports the constants, the managed paths, `resolve_mini_swe_python` and
  `python_meets_mini_swe_minimum`, following ADR-0037 for the SWE-agent specification.
- The selection reads only `SMAG_MINI_SWE_PYTHON`. The SWE-agent variable is not read; a test row pins that.
- The minimum-version check reproduces JavaScript's `Number()` per dot-separated part.

## Evidence

- `tests/fixtures/mini_swe_runtime_spec_parity.json`, generated on Node 24 by
  `tests/fixtures/mini_swe_runtime_spec_generators/gen-mini-swe-runtime-spec.mjs`: constants, 9 resolution rows and 14
  minimum-version rows. Donor paths are `<REPO_ROOT>` tokens.
- `tests/test_mini_swe_runtime_spec_parity.py` (3 tests) compares all of them.
- Mutations on scratch copies, each detected: environment override checked after the managed venv (2 failures); minimum
  minor compared with `>` (4 failures).
- `make verify`: 404 tests OK, skipped=1 (ADR-0009), LOCAL_GAPS=1 (licence). Before: 401. `pyflakes` clean.

## Divergences, gaps and not done

- Like the SWE-agent specification (ADR-0037), the defaults of `MiniSweHost` are not wired to this specification. The host
  still takes `python` as a parameter with a `python3` default. Wiring is a separate decision (GAP).
- The managed venv and the runtime manifest are not created by the port. The pinned version is recorded, not verified.
- The mini-SWE bridge protocol and the command broker are already ported and tested (ADR-0035, mini-SWE host parity).
