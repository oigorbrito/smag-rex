# ADR-0008: Port the SWE-agent bridge host; declare the divergences, including two source defects fixed in the port

Status: accepted (configuration, readiness and the stop behaviour verified; a real SWE-agent run NOT verified)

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

1. **Readiness model match — divergence.** The source checks `ollama list` output with `includes`, so `llama3` matches
   `llama3.1:8b`. Recorded: READY. The port matches the first column exactly, including the implicit `:latest` tag.
   Expected: BLOCKED "required model not installed: llama3".
2. **cancel() during a run — divergence (source defect fixed in the port).** The source uses `spawnSync`, which blocks
   the event loop, so a timer cannot call `cancel()` until the run returns; the recorded cancel is then a no-op. The
   port starts the entry point without blocking, polls every 20 ms for cancel and timeout, and on stop kills the process
   group (SIGTERM, then SIGKILL after 250 ms, as in ADR-0006). Test: `test_cancel_during_run_follows_declared_divergence`
   (the run returns `cancelled` in under 1.2 s, while the entry point sleeps 1.5 s).
3. **Run after an early abort — divergence (source defect fixed in the port).** The source checks `signal.aborted` only
   after the entry point has finished, so it runs once and then reports `cancelled`. The port returns `cancelled` before
   any start attempt. Test: `test_abort_before_start_follows_declared_divergence`, which counts start attempts with a spy
   on the starter, not with the child's log (the log is racy when the child is killed early; a mutation removing the
   check was missed by the log-based count and caught by the spy).

## Evidence

- 12 recorded scenarios reproduced; readiness, execution, exit error, missing trajectory, empty snapshot.
- Run configuration and bundle files equal the captured original (`test_run_configuration_and_bundle_match_original`).
- Mutations (scratch copies): reintroducing the substring match fails the divergence test; changing one byte of the
  `smag_replace` bundle fails the configuration test; removing the snapshot check fails the empty-snapshot test;
  disabling the stop check fails the cancel test; removing the pre-start abort check fails the start-count test.
- No child process of the fake entry point remained after the test run.
- Limit of the stop path: it is tested with a child that sleeps. It is not tested against a child that ignores SIGTERM
  for longer than the grace period beyond the SIGKILL fallback, nor against a real SWE-agent process tree.

## Limits

- NOT verified: a real SWE-agent run, the agent's behaviour, Docker containers, model calls and cost.
- The stub trajectory replaces the real SWE-agent fixture; the trajectory mapping is checked only against that stub.
- Trajectory files are searched in sorted order (source: directory order). Identical when one file exists.
- Windows not covered.
