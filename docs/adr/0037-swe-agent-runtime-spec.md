# ADR-0037: SWE-agent runtime specification

Status: accepted for the scope below. The specification is data and selection logic; it does not install SWE-agent, run it,
or verify the pinned source commit against a real checkout (UNKNOWN_EXTERNAL).

## Context

`swe-agent-runtime-spec.mjs` pins the SWE-agent version and source commit, lays out the managed runtime under
`.smag/runtime/swe-agent`, selects the Python for the entry point, and checks the Python minimum. The port had the
pinned version as a constant in `swe_agent_host.py` and no other part of the specification.

## Decision

- `src/smag_rex/swe_agent_runtime_spec.py` ports the constants, the managed paths, `resolve_swe_agent_python` and
  `python_meets_swe_agent_minimum`.
- The repository root is `src/smag_rex/../..`. The donor derives its root from `packages/smag-governance/src/../../..`;
  both point at the checkout that contains the runtime folder, so the relative layout is the same.
- The minimum-version check reproduces JavaScript's `Number()` on each dot-separated part (`"3."` and `" 3"` are accepted;
  a non-decimal part is NaN and fails).
- `swe_agent_host.py` imports `SWE_AGENT_PINNED_VERSION` from the specification, so the version has one definition.

## Evidence

- `tests/fixtures/swe_agent_runtime_spec_parity.json`, generated on Node 24 by
  `tests/fixtures/swe_agent_runtime_spec_generators/gen-swe-agent-runtime-spec.mjs`: constants, 9 resolution rows
  (environment override, managed venv on Linux and Windows, fallbacks, empty override, managed-path option) and 14
  minimum-version rows. Donor paths appear as `<REPO_ROOT>` tokens.
- `tests/test_swe_agent_runtime_spec_parity.py` (3 tests) compares all of them.
- Mutations on scratch copies, each detected: environment override checked after the managed venv (2 failures); minimum
  minor version compared with `>` instead of `>=` (4 failures).
- The host parity and binding tests still pass after the import (`tests/test_swe_agent_host_parity.py`,
  `tests/test_swe_agent_host_binding.py`).
- `make verify`: 401 tests OK, skipped=1 (ADR-0009), LOCAL_GAPS=1 (licence). Before: 398. `pyflakes` clean.

## Divergences, gaps and not done

- The port's `SweAgentHost` defaults are not changed: its `python` default is still `python3` and its source root comes from
  `SMAG_SWE_AGENT_SOURCE_ROOT`. The donor's `createSweAgentProcessBridge` defaults to `resolveSweAgentPython()`. Wiring
  these defaults changes behaviour when a managed venv exists, so it is a separate decision and remains a GAP.
- The managed venv, the source checkout and the runtime manifest are not created by the port (install is out of scope).
  The pinned commit is recorded, not verified (UNKNOWN_EXTERNAL).
- Windows paths are built with the host's path rules; the parity fixture covers the `win32` file names, not a Windows host.
