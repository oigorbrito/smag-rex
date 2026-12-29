# ADR-0039: SweAgentHost defaults follow the donor's process bridge

Status: accepted for the scope below. Not verified: a real SWE-agent run (UNKNOWN_EXTERNAL).

## Context

ADR-0037 and ADR-0038 ported the runtime specifications and recorded that the host's defaults were not wired to them.
`createSweAgentProcessBridge` in the donor (`swe-agent-process-bridge.mjs`, lines 11–22) takes its defaults from the
specification and from the environment. The port's `SweAgentHost` used `python3`, a constant API base, and a source root
from an environment variable that the donor does not have (`SMAG_SWE_AGENT_SOURCE_ROOT`). Nothing in the repository used
that variable.

## Decision

- `python`: default is `resolve_swe_agent_python()` (`SMAG_SWE_AGENT_PYTHON`, then the managed venv, then `python3`).
- `source_root`: default is the managed source root of the specification. The port's environment variable is removed,
  because the donor does not read one.
- `api_base`: default is `SMAG_SWE_AGENT_OLLAMA_URL` if set, otherwise `http://127.0.0.1:11434`.
- `model`: unchanged. It already falls back to `SMAG_SWE_AGENT_MODEL` and is required (ADR-0007 port).
- Explicit arguments always win. An empty explicit value is kept, as the donor's `??` keeps it.

## Evidence

- Defaults are compared with the donor's source by reading `swe-agent-process-bridge.mjs` lines 11–22. The donor does not
  expose its defaults, so this is inspection, not execution. It is recorded as such.
- `tests/test_swe_agent_host_defaults.py` (8 tests) observes each default through behaviour: the command run for the
  entry point, the configuration written for it, the model name and API base in that configuration, the managed source
  path named in the error when it is absent, and the model requirement. The environment variables are removed per test.
  The Python fallback test skips if a managed venv exists in the checkout.
- Mutation on a scratch copy (Python default ignores the specification): the Python test fails.
- Existing host tests still pass (`tests/test_swe_agent_host_parity.py`, `tests/test_swe_agent_host_binding.py`); they pass
  explicit arguments, so they are not affected by the default.
- `make verify`: 412 tests OK, skipped=1 (ADR-0009), LOCAL_GAPS=1 (licence). Before: 404. `pyflakes` clean.

## Divergences and not done

- Removing `SMAG_SWE_AGENT_SOURCE_ROOT` is a behaviour change for anyone who set it. No such use exists in this repository.
  It is recorded here so that it is visible.
- With a managed venv or source installed, the defaults now choose them. In this checkout neither exists, so the
  defaults produce the same command and failure as before (`python3`, the managed source path missing).
- The mini-SWE host's defaults are not wired to its specification (`MiniSweHost` still takes `python` as a parameter).
  This is a separate GAP, the same decision as ADR-0038.
