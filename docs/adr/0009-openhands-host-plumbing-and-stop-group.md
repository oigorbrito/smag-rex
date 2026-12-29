# ADR-0009: Port OpenHands host plumbing; stop the process group, not only the child

Status: accepted for the ported modules. Not covered: the OpenHands Agent Server bridge, the runtime adapter and probe,
the MCP contract dispatcher and tool list, and the MCP loopback. Real OpenHands runs are NOT verified.

## Scope

Ported in this step, from `smag-governance/src`:
- `openhands-agent-server-env.mjs` — environment for the Agent Server, without sensitive keys.
- `openhands-process-lifecycle.mjs` — stopping a child process and removing its temp directory.
- `openhands-mcp-protocol.mjs` — the MCP handler (initialize, tools/list, tools/call), plus `toMcpCallToolResult`
  from the contract, which the handler needs for every result.

The MCP handler takes the capability dispatcher and the tool list as inputs. The tool list is 252 lines of contract
definitions and comes from `openhands-mcp-contract.mjs`, which is the next step; the tests use the list recorded from
the source, so `tools/list` checks only the wrapping.

## Defect found and fixed in the port (declared divergence)

Probe on the JavaScript original with three children (plain `sleep`, a child ignoring SIGTERM, and a child whose
grandchild holds the output pipe): all three return `STOPPED`, while a `sleep 30` descendant stays alive in each case.
The source signals only the direct child, so descendants outlive it and the status says the run is stopped. For a
control plane that stops an agent server, this is a false PASS: the agent's processes keep running.

Decision: when the child leads its own session, the port signals the process group and reports STOPPED only when the
group is empty. If a child does not lead its group, the port signals only the
child, never a group it does not own. Recorded in the fixture as `divergence` beside the source outcome (ADR-0009).

Tests: `LifecycleParityTests` run the three cases with real processes and check descendants alive after the stop.
Mutation (signal only the child, in a scratch copy): the three stop tests fail.

## Measurement note: zombies

After the group kill, a killed grandchild is reparented to the container's init, which does not reap orphans here, so it
stays as `<defunct>`. `kill(pid, 0)` succeeds for zombies. The test therefore counts a process as alive only if its state
is not `Z`. The recorded source value (one descendant alive) was taken from `ps` output showing `sleep 30`, not
`<defunct>`, so it is a live process, not a zombie.

## Evidence

- 31 tests: 5 environment (including the classifier), 8 lifecycle (1 skipped), 13 protocol, 5 result-mapping edge cases.
- Mutations (scratch copies): signalling only the child fails 3 tests; removing the MCP phase guard fails 1; removing the
  sensitive-key filter fails 2.
- No non-zombie test process remained after the runs.

## Limits, stated plainly

- Skipped: the CLEANUP_WARNING branch of temp-directory removal. Running as root, the failure cannot be produced in this
  environment, so it is recorded as not covered.
- Not tested: a process tree deeper than two levels, a child that ignores SIGKILL (impossible on Linux), and Windows.
- The stop path waits at most the given timeout, then SIGKILL; a group that does not empty reports `DESCENDANTS_REMAIN`,
  which no test currently produces.
