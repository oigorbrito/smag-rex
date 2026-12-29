# smag-rex

🇬🇧 English · [🇧🇷 Português](README.pt-BR.md)

`smag-rex` is a Python port of the SMAG governance and execution modules. It consolidates the Node/TypeScript
`oigorbrito/old-smag` and the Python `oigorbrito/old-rex` into one codebase, as decided in ADR-0001. The donor
repositories are the reference and are not archived yet.

> Repository: `oigorbrito/smag-rex`. The donor repositories are kept as references: `oigorbrito/old-rex` (former
> `smag-rex`) and `oigorbrito/old-smag` (former `smag`). The Python package is `smag_rex` (`src/smag_rex/`).

**STATUS: NOT_RELEASED.** No release has been made. No license file is committed yet (see `LICENSE-SELECT.md`;
OSPS-LE-03.01 is a GAP and a maintainer decision).

## What is ported and how it is checked

Each ported module has a parity fixture recorded from the Node original and a Python replay test. A fixture row
compares the port with the source outcome, or with a declared divergence (`docs/adr/`). The module list, scope and
divergences are in `docs/ARCHITECTURE.md`; the decisions are in `docs/adr/`.

Passing parity tests show that the port matches the recorded scenarios. They do not show that a real executor run
works. Real executor runs (Codex, OpenCode, OpenHands, mini-swe-agent, SWE-agent), Windows execution, and the GitHub
mission intake are not verified here. See `docs/audits/migration-gate-status.md`.

## Verification

Python 3.13, standard library only (no install step).

```bash
make verify
```

This runs `python scripts/harness.py` (repository checks) and `python -m unittest discover -s tests -v`. The Node
original is needed only to regenerate fixtures; see `tests/fixtures/README.md`.

## Repository layout

- `src/smag_rex/` — the ported modules (Python package `smag_rex`).
- `tests/` — parity replays and harness tests; `tests/fixtures/` — recorded fixtures and their generators.
- `docs/` — architecture, testing, maturity, ADRs, audits.
- `policy/project-state.json` — observable project facts used by the harness.

## Defect reporting

Use GitHub Issues for non-sensitive defects. Security vulnerabilities must follow `SECURITY.md`.

## Maturity semantics

`product_stage` in `policy/project-state.json` is informational only. The normative target is `osps_target_level`;
see `docs/MATURITY.md`.
