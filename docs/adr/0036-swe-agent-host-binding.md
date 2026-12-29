# ADR-0036: SWE-agent adapter bound to the process host

Status: accepted for the scope below. Not verified: a real SWE-agent run (G2, UNKNOWN_EXTERNAL: the agent, Docker, Ollama
and model credentials are not present here). The binding is tested with the host's stand-in entry point.

## Context

ADR-0035 ported the SWE-agent adapter and left its binding to `SweAgentHost` as a GAP. The adapter talks to a bridge
through a dict contract; the host (`swe_agent_host.py`) takes keyword arguments and blocks while the entry point runs.

## Decision

- `create_swe_agent_host_runtime_adapter(model=..., **host_options)` in `src/smag_rex/swe_agent_adapter.py` builds the
  adapter with a `SweAgentHost`. Host options (python, source_root, spawn, run, env, api_base, ...) pass through unchanged.
  The host requires a model; the adapter does not.
- `_SweAgentHostBridge` maps the adapter contract onto the host: `execute` passes `workspaceSnapshot` as
  `workspace_snapshot`; `readiness` and `execute` run in a worker thread (`asyncio.to_thread`), so the event loop stays
  free to call `cancel()`. `cancel()` sets the host's flag, which the running entry point polls.
- `create_runtime` accepts a synchronous or asynchronous bridge factory.

## Evidence

- `tests/test_swe_agent_host_binding.py` (5 tests) runs the whole chain: the adapter, the real host, real `git`, the source
  stub, and the stand-in entry point. Asserted: a submitted patch is applied to the workspace through the capability
  boundary (status PASS, `a.txt` changed, tool-call sequence preserved); `adapter.cancel()` stops the entry point
  (CANCELLED, no write); a non-zero exit is FAILED with the error text, not PASS; readiness reports the host's BLOCKED
  reason; a missing model is refused with the host's message.
- The stand-in entry point gained one mode, `submit-patch`, which reads its patch from `SWEFAKE_PATCH` and writes a valid
  observe-mutate-reobserve-submit trajectory. The existing modes are unchanged: `tests/test_swe_agent_host_parity.py`
  (14 tests) still passes.
- Mutation on a scratch copy (`cancel()` not forwarded to the host): the cancel test fails. It fails with a validation
  error rather than an assertion, because the uncancelled run completes and its trajectory is the old one. The detection
  is real; the message is indirect.
- `make verify`: 398 tests OK, skipped=1 (ADR-0009), LOCAL_GAPS=1 (licence). Before: 393. `pyflakes` clean.

## Divergences, gaps and not done

- The host's `execute` is synchronous and runs in a thread; the donor's bridge uses `spawnSync`, which blocks. ADR-0008
  already records the non-blocking port; this binding inherits it.
- The stand-in entry point is not the SWE-agent agent. The binding is verified; the agent's behaviour is not
  (UNKNOWN_EXTERNAL).
- `swe-agent-runtime-spec.mjs` (version pin, Python minimum, managed venv) is still not ported; it is a separate GAP.
