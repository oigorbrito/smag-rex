# Architecture

**STATUS: PROVISIONAL**

This file starts intentionally small. It must describe the observed architecture, not the intended architecture.

## Purpose

TBD.

## System boundary

TBD.

## Components

- `src/smagx/path_policy.py` — protected-path policy (allow / deny / override / ignore, fail-closed). Ported from `smag-governance/src/path-policy.mjs`; equivalence is checked by `tests/fixtures/path_policy_parity.json` (360 verdicts recorded from the original module).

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
