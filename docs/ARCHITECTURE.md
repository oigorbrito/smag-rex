# Architecture

**STATUS: PROVISIONAL**

This file starts intentionally small. It must describe the observed architecture, not the intended architecture.

## Purpose

TBD.

## System boundary

TBD.

## Components

- `src/smagx/path_policy.py` — protected-path policy (allow / deny / override / ignore, fail-closed). Ported from `smag-governance/src/path-policy.mjs`; equivalence is checked by `tests/fixtures/path_policy_parity.json` (360 verdicts recorded from the original module).
- `src/smagx/secret_redaction.py` — exact-match secret redaction and sensitive env collection. Ported from `smag-governance/src/secret-redaction.mjs`; parity via `tests/fixtures/secret_redaction_parity.json` (19 recorded cases).
- `src/smagx/executor_routing.py` — executor route classification and availability resolution. Ported from `executor-routing-policy.mjs`; parity via `tests/fixtures/executor_routing_parity.json` (70 recorded cases).
- `src/smagx/executor_fallback.py` — supervised fallback chain (fallback only after RUNTIME_FAILED, explicit execution log). Ported from `executor-fallback.mjs`; parity via `tests/fixtures/executor_fallback_parity.json` (9 scripted cases). The source's J8 authorization check is unreachable through this entry point; recorded in the module docstring and a test.
- `src/smagx/process_runner.py` — single child-process runner (POSIX path only): minimal/allowlist/inherit environment policy, output redaction, timeout and cancel that kill the process group. Ported from `smag-governance/src/process.mjs` and `environment.mjs`; parity via `tests/fixtures/process_runner_parity.json` (10 scenarios run on real `sh`). Windows invocation is not ported and not verified; see ADR-0006.
- `src/smagx/mini_swe_host.py` — host side of the mini-SWE-agent bridge (line protocol: READY, EVENT, ACTION_REQUEST, RESULT, RUN_ERROR; cancel; sensitive environment filter; model-config secret check). Ported from `mini-swe-process-bridge.mjs`; parity via `tests/fixtures/mini_swe_bridge_parity.json` (15 scenarios against a protocol simulator and the reference bridge's library-missing path). The real mini-swe-agent run is not verified here; one declared divergence (spawn retry, ADR-0007).
- `src/smagx/swe_agent_host.py` — SWE-agent bridge: readiness from `docker info` and `ollama list`, and one run in a donor git repository with a governed tool bundle. Ported from `swe-agent-process-bridge.mjs`; parity via `tests/fixtures/swe_agent_bridge_parity.json` (12 scenarios) and the captured run configuration and bundle (`swe_agent_capture_submit.json`). A stand-in entry point replaces SWE-agent. Declared divergence: exact model match (ADR-0008). Known defects kept as expected failures: cancel during a run and run after an early abort (ADR-0008).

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
