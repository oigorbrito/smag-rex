# ADR-0002 — Canonical base drift semantics

**Status:** Accepted (confirmed by the maintainer, 2026-12-28).

## Context

Three implementations of directory fingerprinting exist in `smag`:

| Location | Ignore policy | Size in entry | Sorted | Excludes `node_modules` |
|---|---|---|---|---|
| `supervise.mjs` (promotion gate) | yes (recorded as observation) | yes | no (readdir order) | no |
| `smag-core.mjs` | no | no | no | no |
| `mutation-adequacy.mjs` | no | no (content only, absolute path in hash) | yes | yes |

## Decision

1. The implementation in `supervise.mjs` is canonical. It is the one that guards promotion.
2. In `smagx`, entries are sorted by name so the fingerprint is deterministic.
3. Paths matched by the ignore policy are not fingerprinted and ignored directories are not walked. Each is recorded as an observation and the baseline is flagged `partialObservation`. Changes under ignored paths do not block promotion. This is an explicit operator decision, not silent omission.
4. Fixed as a single function: `src/smagx/base_drift.py`.

## Verified by

- `tests/fixtures/base_drift_parity.json`: 14 scenarios on real directory trees, produced by the original functions. Drift decisions and ignored observations match.
- Mutation of ignored-path exclusion is detected.

## Known limits (preserved, not changed by this ADR)

- **File mode is not fingerprinted.** A permission-only change (for example `chmod +x` on a script) is not drift. Recorded in `base_drift_parity.json` as `mode-change-only`. Closing this changes the gate's semantics and needs its own decision.
- **Ignored changes do not block.** A change under an ignored path (for example `dist/`) passes the gate silently apart from the observation. An operator who wants stricter behaviour must narrow the ignore policy.

## Consequences

- `smag-core.mjs` and `mutation-adequacy.mjs` are not changed by this ADR. Their use of different fingerprints remains a risk until they are migrated to the single function.
