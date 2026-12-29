# ADR-0015: Port the OpenHands runtime adapter (both variants)

Status: accepted, with three declared divergences and one open risk. Source:
`smag-governance/src/openhands-runtime-adapter.mjs` (`createOpenHandsRuntimeAdapter`,
`createOpenHandsAgentServerRuntimeAdapter`).

## Decision

The adapter wires the bridge, the capability boundary (`network: deny`) and the MCP loopback behind the embedded
contract. The Python port is `src/smag_rex/openhands_runtime_adapter.py`. Both variants are ported:

- `create_openhands_runtime_adapter`: takes a bridge factory.
- `create_openhands_agent_server_runtime_adapter`: builds the Agent Server bridge after `assert_loopback_agent_server`.
  Time options are milliseconds in and seconds into the Python bridge.

## Evidence

- `tests/fixtures/openhands_runtime_adapter_parity.json`: 25 recorded scenarios from the source, with scripted bridges.
  Bridge behaviours (`submit`, `hang`, `throw`, ...) are implemented identically on both sides. `submit` makes real MCP
  HTTP calls (initialize, notifications/initialized, tools/call) to the loopback endpoint the adapter started.
- `tests/test_openhands_runtime_adapter_parity.py`: 27 tests, all passing. Each compares the outcome and the bridge log
  (execute calls, signal state at start, cancel reasons, dispose calls, task, MCP keys).
- Mutations in scratch copies, each detected: execution-active guard removed (1 failure); pre-aborted signal propagation
  removed (1); PASS-without-submit downgrade removed (1).

## Declared divergences (source behaviour kept as evidence in the fixture)

1. Concurrent execute (`ADR-0015-concurrent`). The source checks for an active execution, then awaits the loopback
   server before it records one. A second execute started in that window also runs: two servers, two bridge calls
   (recorded: `executeCalls: 2`). The port has no await between the check and the claim, so the second call is rejected
   with `OpenHands runtime already has an active SMAG staging execution` (one bridge call).
2. Pre-aborted caller signal (`ADR-0015-pre-aborted`). The source never reads the caller's signal at start, so an
   already-aborted signal starts a full run (recorded: `PASS`). The port aborts the controller before the bridge runs,
   and the bridge returns CANCELLED (ADR-0011).
3. Signal without a listener API. The source calls `addEventListener?.(...)`: a signal without it is silently ignored,
   and the abort never reaches the run. The port refuses such a signal with a TypeError. Not in the fixture: this is a
   port-side guard found while testing. The test is `test_signal_without_listener_api_is_refused`.

## Open risk (mirrored, not fixed)

External abort settles the run only if the bridge honours its signal. The source's `execute` does not resolve on an
external abort by itself: a bridge that ignores its signal keeps `execute` pending until `cancel` or `dispose` is called.
The real Agent Server bridge observes its signal (ADR-0011, `wait` and listeners), so the exposure is limited to
non-cooperative bridges. Recorded as a source behaviour in the fixture (`external-abort-cooperative-bridge` covers the
cooperative case only). A fix would change `cancel` semantics; left for a separate decision.

## Not verified

- No real OpenHands process ran against the adapter. That is an external gate (G2, UNKNOWN_EXTERNAL).
- The Agent Server factory is checked for its guards and identity only; the bridge's HTTP behaviour is covered by ADR-0011.
