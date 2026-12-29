# ADR-0014: Port the SMAG MCP loopback and the in-process fixture server

Status: accepted, with declared limits. Source: `smag-governance/src/openhands-mcp-loopback.mjs` and
`openhands-mcp-fixture-server.mjs`.

## Decision

The loopback is the HTTP endpoint the OpenHands agent calls. It binds 127.0.0.1 on an ephemeral port, requires a Bearer
token compared in constant time, accepts only `POST /mcp` with JSON content and an Accept header listing JSON and
event-stream, and requires the negotiated protocol version after `initialize`. Status codes and error bodies follow the
source.

The fixture server is the same JSON-RPC surface without HTTP, for tests that do not need a socket.

## Evidence

- `tests/fixtures/openhands_mcp_loopback_parity.json` was recorded with a Node HTTP client against the source loopback
  (real HTTP, 31 requests, fixed token), plus fixture-server and constructor cases.
- `tests/test_openhands_mcp_loopback_parity.py` (4 tests) replays the same requests with `http.client` and compares
  status, the selected headers, bodies, diagnostics and trajectory.
- Mutations in scratch copies, both detected: token check disabled (5 failures), protocol-version check disabled (2).

## Defect found while porting (not in the source)

The first Python port passed its unit tests and failed the replay: the boundary exposes snake_case methods, while the
dispatcher calls the contract names (`listFiles`, `readFile`, ...). The tests had used a fake boundary with the JS names,
so they did not catch it. Fix: explicit aliases on `CapabilityBoundary` for the contract names. Lesson recorded: an
integration replay with the real boundary is required before a port counts as verified.

## Declared divergences and limits

- Chunked request bodies are refused with `request-body-read-failed` (status 400). The source reads them. OpenHands
  sends `Content-Length`; this is not verified against a real OpenHands client.
- Requests are processed one at a time under a lock. The source runs on a single event loop with the same serial effect.
- Socket timeouts are the standard library defaults, not the source's 10 s request and header timeouts.
- The fixture's `jsonrpc` message (`must equal 2.0`) and the protocol handler's (`must be 2.0`) are both kept.
- Not verified: a real OpenHands agent calling this endpoint. That is an external gate (G2, UNKNOWN_EXTERNAL).
