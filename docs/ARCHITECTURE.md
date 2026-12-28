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
