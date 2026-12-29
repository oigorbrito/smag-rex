# ADR-0010: Port the SMAG MCP dispatcher, tool definitions and trajectory guard

Status: accepted. No behaviour divergence in this step. The capability boundary is a stand-in; real file access is not ported.

## Scope

From `smag-governance/src`:
- `openhands-mcp-contract.mjs`: the six tool definitions, argument validation, the dispatcher, and the trajectory mapping.
- `executor-harness.mjs`: `createHarnessTrajectoryGuard` and `classifyAction`. The repository-map builder in the same
  file is not ported.

## Decisions

1. **Tool definitions come from the source, not from retyping.** The contract is exported to
   `src/smag_rex/data/openhands_mcp_tools.json`; `ToolListParityTests` compares it with the list recorded from the
   source. To regenerate it, import `SMAG_OPENHANDS_MCP_TOOLS` from the source's `openhands-mcp-contract.mjs` and write it as JSON; the source commit is the one recorded in the fixture's generator field.
2. **The boundary is an input.** The dispatcher checks arguments, applies the observation-before-mutation rule, the
   post-mutation observation rule before submit, and the mutation limit, then passes results through the same
   normalization as the source. File access is the boundary's job and is not part of this port.
3. **Integers follow JavaScript.** `Number.isInteger(2.0)` is true, so `2.0` is accepted and `1.5` is rejected. The JSON
   fixture cannot carry `2.0` (JSON.stringify writes it as `2`), so a direct test covers the float case. Mutation: the
   integer rule restricted to Python `int` fails that test.

## Evidence

- 23 tests: 19 replayed dispatcher scenarios (step outcomes, boundary calls and guard snapshots), tool-list equality, the
  dispatcher's tool list, the action classifier, and the float cases.
- Mutations (scratch copies): removing the observation-before-mutation rule fails 1 test; removing the post-mutation rule
  fails 1; removing the mutation limit fails 1; restricting integers to Python `int` fails the float test.

## Open point (not a verified defect)

A mutation whose boundary result has `ok: false` does not count toward the mutation limit, and does not reset the
post-mutation observation count. The source behaves this way and the port keeps it, recorded as scenario
`failed-mutation-is-not-counted`. Whether this is correct depends on whether a failed write can leave a partial change.
The boundary contract does not say, and this environment cannot show it. The owner of the boundary must decide.

## Limits

- The boundary is a stand-in. Path policy, staging, and the real file operations are outside this port.
- The agent-server bridge, the runtime adapter and probe, and the MCP loopback are still not ported.
- Real OpenHands runs are not verified.
