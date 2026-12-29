# Architecture

**STATUS: PROVISIONAL**

This file starts intentionally small. It must describe the observed architecture, not the intended architecture.

## Purpose

TBD.

## System boundary

TBD.

## Components

- `src/smag_rex/path_policy.py` — protected-path policy (allow / deny / override / ignore, fail-closed). Ported from `smag-governance/src/path-policy.mjs`; equivalence is checked by `tests/fixtures/path_policy_parity.json` (360 verdicts recorded from the original module).
- `src/smag_rex/secret_redaction.py` — exact-match secret redaction and sensitive env collection. Ported from `smag-governance/src/secret-redaction.mjs`; parity via `tests/fixtures/secret_redaction_parity.json` (19 recorded cases).
- `src/smag_rex/executor_routing.py` — executor route classification and availability resolution. Ported from `executor-routing-policy.mjs`; parity via `tests/fixtures/executor_routing_parity.json` (70 recorded cases).
- `src/smag_rex/executor_fallback.py` — supervised fallback chain (fallback only after RUNTIME_FAILED, explicit execution log). Ported from `executor-fallback.mjs`; parity via `tests/fixtures/executor_fallback_parity.json` (9 scripted cases). The source's J8 authorization check is unreachable through this entry point; recorded in the module docstring and a test.
- `src/smag_rex/process_runner.py` — single child-process runner (POSIX path only): minimal/allowlist/inherit environment policy, output redaction, timeout and cancel that kill the process group. Ported from `smag-governance/src/process.mjs` and `environment.mjs`; parity via `tests/fixtures/process_runner_parity.json` (10 scenarios run on real `sh`). Windows invocation is not ported and not verified; see ADR-0006.
- `src/smag_rex/mini_swe_host.py` — host side of the mini-SWE-agent bridge (line protocol: READY, EVENT, ACTION_REQUEST, RESULT, RUN_ERROR; cancel; sensitive environment filter; model-config secret check). Ported from `mini-swe-process-bridge.mjs`; parity via `tests/fixtures/mini_swe_bridge_parity.json` (15 scenarios against a protocol simulator and the reference bridge's library-missing path). The real mini-swe-agent run is not verified here; one declared divergence (spawn retry, ADR-0007).
- `src/smag_rex/swe_agent_host.py` — SWE-agent bridge: readiness from `docker info` and `ollama list`, and one run in a donor git repository with a governed tool bundle. Ported from `swe-agent-process-bridge.mjs`; parity via `tests/fixtures/swe_agent_bridge_parity.json` (12 scenarios, 3 with declared divergence) and the captured run configuration and bundle (`swe_agent_capture_submit.json`). A stand-in entry point replaces SWE-agent. Declared divergences (ADR-0008): exact model match; cancel stops a running entry point; an aborted signal never starts it.
- `src/smag_rex/openhands_env.py`, `src/smag_rex/openhands_lifecycle.py`, `src/smag_rex/openhands_mcp.py` — OpenHands host plumbing: Agent Server environment, process and temp-directory lifecycle (stops the process group; declared divergence ADR-0009), and the MCP protocol handler with the result mapper. Parity via `tests/fixtures/openhands_modules_parity.json`. `src/smag_rex/openhands_mcp_contract.py` — SMAG MCP dispatcher (argument checks, observation-before-mutation, post-mutation observation before submit, mutation limit) and the trajectory guard; tool definitions in `src/smag_rex/data/openhands_mcp_tools.json`. Parity via `tests/fixtures/openhands_mcp_dispatch_parity.json` (19 scenarios) and the recorded tool list (ADR-0010). The boundary is the ported capability boundary (ADR-0013). `src/smag_rex/openhands_agent_server_bridge.py` — Agent Server control loop (create, poll, finished stability, corrective continuation, timeout, liveness, cancel, dispose), with two declared divergences (ADR-0011): a synchronous claim for concurrent execute, and no run for a pre-aborted signal. Default transport is urllib; tested with scripted fetch and a real loopback HTTP server. `src/smag_rex/openhands_runtime_spec.py` and `openhands_runtime_probe.py` — pinned packages, interpreter resolution, package and import probes (stub-tested; no real OpenHands install), manifest inspection (ADR-0012). `src/smag_rex/capability_boundary.py` — file authority for embedded runtimes: contained operations, real-path policy checks, command execution with process-group timeout (ADR-0013; declared divergence). `src/smag_rex/openhands_mcp_loopback.py` — HTTP endpoint for the OpenHands agent (127.0.0.1, Bearer token, protocol-version check) and `openhands_mcp_fixture_server.py` (in-process) (ADR-0014; chunked bodies refused, declared). `src/smag_rex/openhands_runtime_adapter.py` — both OpenHands runtime adapters (ADR-0015; three declared divergences). `src/smag_rex/mini_swe_command_broker.py` — mini-SWE shell surface: allowlist, host-escape checks, `smag-*` virtual commands, isolated broker with attestation (ADR-0016). `src/smag_rex/native_executor.py` and `provider_layer.py` — the native executor's Responses loop and CLI; tool contract extracted from source (ADR-0016; local helpers are dead code in the source and not ported). `src/smag_rex/codex_isolation.py` and `executor_discovery.py` — Codex isolation provider and Codex executor probe (ADR-0017; the real Codex run is not verified). `src/smag_rex/runtime_rebuild.py` and the OpenCode probe (ADR-0018; the real OpenCode run is not verified). `src/smag_rex/windows_invocation.py` — Windows command resolution and shell validation as pure functions (ADR-0019; not wired into `run_process`; Windows execution UNVERIFIED). `src/smag_rex/startup_readiness.py` — executor readiness barrier and executable resolution (ADR-0020; the real `--version` runs are not verified). `src/smag_rex/retry_budget.py` and `src/smag_rex/no_progress.py` — budget states, budget gate, bounded retry, no-progress detector and fingerprint (ADR-0021; not yet wired into a supervised run). `src/smag_rex/supervisor_decisions.py` — supervisor completion, dispatch authority and definition validation (ADR-0022; the supervise loop that calls them is not ported). `src/smag_rex/git_workspace.py` — git.mjs workspace operations on POSIX (ADR-0023); the Windows branch of `copyWorkspaceTree` is not ported. `src/smag_rex/provenance.py` and `src/smag_rex/approval.py` — execution provenance (deterministic parts, probes injected) and durable approval grants (ISO date subset; other date formats fail closed) (ADR-0024). `src/smag_rex/mutation_adequacy.py` and `src/smag_rex/simple_mutation_provider.py` — mutation adequacy gate, fail-closed where the source counted execution errors as kills (ADR-0025). `src/smag_rex/isolation.py` — isolation requirement gate; the trust model of provider attestations is unchanged (ADR-0026). `src/smag_rex/evidence_package.py`, `reproduction_manifest.py`, `executor_harness.py` and `js_values.py` — evidence package, reproduction manifest and executor harness (ADR-0027). `src/smag_rex/supervise.py` — the supervise orchestration for scripted runs; real executor, acceptance and durable approval paths are not verified (ADR-0028). `src/smag_rex/supervise_retry.py` — bounded retry, no-progress and REPLAN around supervise, with planning-field-only authority and trusted runtime rebuild (ADR-0029; the real planner is not verified). `src/smag_rex/supervisor_session.py` — supervisor lifecycle (build, readiness, run, lifecycle events, completion) with scripted-parity coverage (ADR-0030). `src/smag_rex/mission_state.py` — mission schema, status derivation, eligibility, Work Unit transitions and atomic save/load (ADR-0031). `src/smag_rex/operator_supervision.py` and `src/smag_rex/mission_runner.py` — operator retry config and the mission step and run loop, with the source's post-save defect preserved and declared (ADR-0032). Not ported: the GitHub mission intake (`github-mission-intake.mjs`, network-dependent), the release gate, benchmarks, smag-core and GitHub modules, the Windows taskkill kill tree, the CLI for the supervisor (`smag.mjs`), worktree isolation, and the SWE-ReX runtime.

## External interfaces

None established yet.

## Data flow

Not yet established.

## Security-relevant trust boundaries

Not yet established.

## Invariants

- Documentation must not claim the existence of components or controls that do not exist.
- Architecture changes that modify interfaces, trust boundaries, build/release behavior, or dependency topology must update this document.

## Decision log

Record material architectural decisions in version control, here or in dedicated ADR files when the number/complexity of decisions warrants it.
