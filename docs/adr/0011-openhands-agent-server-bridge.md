# ADR-0011: Port the OpenHands Agent Server bridge; claim the bridge synchronously; never start an aborted run

Status: accepted for the ported bridge. Real OpenHands execution is NOT verified: no Agent Server runs here.

## Scope

From `smag-governance/src/openhands-agent-server-bridge.mjs` (670 lines): readiness, the execute control loop
(create conversation, poll events and state, finished stability, corrective continuation, timeout, liveness, cancel,
dispose), validation of the SMAG MCP config, the non-secret LLM config and its Ollama normalization, the task renderer,
and the diagnostics summaries.

The port is `src/smag_rex/openhands_agent_server_bridge.py`. Transport is injected; the default is urllib in a worker thread.

## Declared divergences (both found by probing the source)

1. **Concurrent execute.** The source checks `active` and sets it only after `await fs.mkdtemp`. Two calls both pass the
   check. Probe: two conversations are created (two POST create requests) and both reach PASS.
   Port: the bridge is claimed synchronously, before any await. The second call is rejected with
   "already has an active conversation" before any request.
2. **Pre-aborted signal.** The source adds an abort listener, which never fires for a signal that is already aborted.
   Probe: a run starts and reaches PASS. Port: returns CANCELLED before any request and before a workspace is created.

Both are recorded in `tests/fixtures/openhands_agent_server_bridge_parity.json` with the source outcome and the port
outcome (`divergence` field).

## Evidence

- Fixture: 66 scenarios recorded from the source with scripted fetch (no network): 26 execute, 6 validation,
  readiness, 10 constructor, idle cancel and dispose, 22 pure-function cases (LLM normalization, task rendering,
  metrics, event and state summaries).
- Tests: 31 pass. They include a real loopback HTTP test of the default urllib transport (session header, create,
  events, state, delete, PASS).
- Mutations (scratch copies), each detected by at least one test: removing the synchronous claim; removing the
  pre-aborted check; removing corrective continuation; removing the secret check; removing the Ollama host-local check;
  removing event pagination; removing the abort handling in the catch block; removing the conversation delete;
  breaking the bearer redaction.

## Parity notes (not divergences, but stated)

- Timing-dependent scenarios (liveness timeout, overall timeout) record a loop count that depends on the clock. They are
  compared by outcome and by the shape of their tail (create first; interrupt then delete last). The fixture marks them
  with `timing`.
- Cancel scenarios: the source sends the interrupt request synchronously inside cancel(); the port schedules it as a task.
  Those scenarios compare requests without order. Recorded, not hidden.
- The Ollama base-URL normalization throws `TypeError("Invalid URL")` for an unparseable URL; the source throws the
  platform `TypeError`. Message text matches for the cases recorded.
- `Infinity` in the fixture is stored as JSON `null`. The port skips non-finite costs, so both sides give the same
  result for that case.

## Limits, stated plainly

- Not verified: a real OpenHands Agent Server, real LLM calls, MCP loopback under a real agent.
- urllib cannot be cancelled at socket level. On cancel, the bridge stops waiting for the in-flight request (the thread
  finishes on its own, bounded by the 30 s socket timeout). Not tested under a hung server.
- `String()` coercion of non-string `execution_status` and of object-valued event fields is simplified to `str()`.
  Not exercised by the fixture.
- Code-point slicing of diagnostics differs from JavaScript UTF-16 slicing for characters outside the BMP.
- Not ported: the runtime adapter and probe, the MCP loopback, and the fixture server.
