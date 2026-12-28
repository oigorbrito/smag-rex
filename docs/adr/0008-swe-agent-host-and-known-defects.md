# ADR-0008: Port the SWE-agent bridge host; declare one divergence, keep two defects as expected failures

Status: accepted (configuration and readiness verified against recorded output; a real SWE-agent run NOT verified)

## Context

`smag-governance/src/swe-agent-process-bridge.mjs` prepares a donor git repository from a governed snapshot, writes a
tool bundle (`smag_list`, `smag_search`, `smag_view`, `smag_replace`, `submit`), writes a SWE-agent run configuration,
runs SWE-agent with `spawnSync`, and maps the trajectory to a result. Readiness requires Docker and an Ollama model.

None of these are available here: no Docker, no Ollama, no SWE-agent sources, and the trajectory fixture is absent. The
port is therefore checked against recorded output from the original, with stand-ins for the external pieces.

## Method

- The original ran against a stand-in entry point (`swe_agent_fake_python.py`), a stub trajectory and fake `docker`/`ollama`
  answers. The stand-in records each invocation and captures the configuration and bundle it received.
- The port reproduces the same scenarios. Configuration and bundle files are compared with the captured original; the
  comparison passes, which checks the transcription of the bundle text.

## Decisions

1. **Readiness model match — divergence (fixed in the port).** The source checks `ollama list` output with `includes`, so
   `llama3` matches `llama3.1:8b`. Recorded: READY. The port matches the first column exactly, including the implicit
   `:latest` tag. Expected: BLOCKED "required model not installed: llama3". This is the only behaviour change in the port.
2. **cancel() during a run — defect, kept as an expected failure.** The source uses `spawnSync`, which blocks the event
   loop, so a timer cannot call `cancel()` until the run returns; the recorded cancel is then a no-op. The Python port is
   synchronous for the same reason, and a thread could call cancel during the run, but nothing stops the child process.
   The test `test_cancel_from_another_thread_stops_the_run_early` expects an early stop; it fails, which is recorded.
3. **Run after an early abort — defect, kept as an expected failure.** The source checks `signal.aborted` only after the
   entry point has finished. Recorded: the entry point runs once and the result is `cancelled`. The test
   `test_abort_before_start_does_not_spawn` fails, which is recorded.

## Why defects 2 and 3 are not fixed here

Fixing them means making the run asynchronous and killing the child process, as `mini-swe-process-bridge.mjs` and the
process runner (ADR-0006) already do. That changes the design of this bridge, not one line, and needs a decision on the
shape of the port. It is left for a separate decision.

## Evidence

- 12 recorded scenarios reproduced; readiness, execution, exit error, missing trajectory, empty snapshot.
- Run configuration and bundle files equal the captured original (`test_run_configuration_and_bundle_match_original`).
- Mutations (scratch copies): reintroducing the substring match fails the divergence test; changing one byte of the
  `smag_replace` bundle fails the configuration test; removing the snapshot check fails the empty-snapshot test.

## Limits

- NOT verified: a real SWE-agent run, the agent's behaviour, Docker containers, model calls and cost.
- The stub trajectory replaces the real SWE-agent fixture; the trajectory mapping is checked only against that stub.
- Trajectory files are searched in sorted order (source: directory order). Identical when one file exists.
- Windows not covered.
