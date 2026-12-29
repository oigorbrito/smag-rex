# ADR-0001 — Consolidate `old-smag` and `old-rex` into `smag-rex`

**Status:** Accepted (plan). Not yet implemented. No repository has been archived or deleted.

## Context

Two repositories overlap in concept and partly in function:

- `oigorbrito/old-smag` — TypeScript/Bun monorepo, product layer for supervised coding executors (Codex, OpenCode).
- `oigorbrito/old-rex` — Python runtime lineage (SWE-ReX) plus a small SMAG-style governance core, supervising mini-SWE-agent and SWE-agent.

Maintaining two near-parallel repositories duplicates effort and makes the state of each harder to audit.

## Evidence (measured 2026-12-28, shallow clones of `main`/default branches)

| Measure | `old-smag` | `old-rex` |
|---|---|---|
| Files tracked | 6,866 | 173 |
| Governance code | ~16,850 lines (`packages/smag-governance`) | ~505 lines (`src/smag_rex`) |
| Test result | 775 run: 773 pass, 2 fail | 37 pass, 2 skipped (after installing `pytest-asyncio`; 5 initial failures were a missing dependency) |
| Content overlap | — | 0 files identical at the same path; 1 file identical under any path; 167 of 173 paths absent from `old-smag` |

Keyword presence in source (files matching):

| Capability | `old-smag` | `old-rex` |
|---|---|---|
| Protected-path policy | 7 | 0 |
| Secret redaction | 6 | 0 |
| Base-drift detection | 3 | 0 |
| Codex / OpenCode executors | 21 | 0 |
| CLI / doctor / daemon | 16 | 4 |
| Worktree isolation | 1 | 0 |
| Approval / evidence / acceptance | 19 / 36 | 17 / 37 |
| mini-SWE / SWE-agent executors | 12 | 27 |
| Benchmarks | 7 | 1 |

Conclusion from the measurements: the two repositories share governance concepts (authority, approval, evidence, acceptance) but **not** functions. Deleting `old-smag` would remove capabilities that `old-rex` does not have.

Constraints recorded in the source projects:

- `old-rex` pins its executable baseline to a repository SHA; a new baseline requires a separate promotion decision (`old-rex/docs/smag-rex/current-state.md`).
- `old-rex` forbids publication under the inherited SWE-ReX identity.
- `old-rex` requires mechanism-by-mechanism evaluation, not wholesale merge (`old-rex/README.md`, ADR-0003).

## Decision

1. `smag-rex` becomes the single repository for the consolidated project.
2. It starts **clean**: no history import. `old-smag` and `old-rex` remain available as archived references.
3. Modules are migrated one at a time. A module enters `smag-rex` only if it passes tests on the source side and on `smag-rex`.
4. Duplicate concepts are resolved per module by a recorded comparison: the implementation with stronger passing evidence is kept; the other is dropped with a note.
5. Neither source repository is archived until **all** gates in the next section pass.

## Gates before archiving `old-smag` or `old-rex`

- G1. Every capability in the evidence table above that `old-smag` (or `old-rex`) provides has an equivalent in `smag-rex`, or an explicit recorded decision to drop it.
- G2. `smag-rex` runs the equivalent test suites with results at least as strong as the source suites (773/775 and 37/39 baselines, with the two known failures investigated, not ignored).
- G3. Protected-path, redaction, and base-drift behaviour are verified by tests in `smag-rex`, not only by inspection.
- G4. The `old-rex` baseline identity question is resolved by a separate promotion decision, if the executable baseline changes.
- G5. Local harness (`python scripts/harness.py`) and unit tests (`python -m unittest discover -s tests -v`) pass in `smag-rex`.

## Order of work

1. Phase 1 (this ADR): record decision and criteria. No product code.
2. Phase 2: migrate candidate modules in this order, each with tests on both sides: protected-path policy, secret redaction, base-drift detection, then the governance core (authority, approval, evidence, acceptance).
3. Phase 3: evaluate executors (Codex/OpenCode from `old-smag`; mini-SWE/SWE-agent from `old-rex`).
4. Phase 4: archive sources after gates G1–G5 pass.

## Consequences

- `smag-rex` starts with harness state `LOCAL_GAPS=1` (no license selected, OSPS-LE-03.01). This ADR does not select a license; that is a separate decision.
- History of `old-smag` and `old-rex` is not carried over. Anyone needing it must consult the archived repositories.
- The consolidation is reversible until Phase 4.

## Risks

- Loss of behaviour that is not covered by tests in the source repositories. Mitigation: G2 and G3 require explicit test evidence.
- Identity drift in `old-rex` baseline. Mitigation: G4.
- The `old-smag` repository is described as "historical" in `old-rex` documentation while its own README presents it as an active product. This contradiction is recorded here and is not resolved by this ADR.
