# ADR-0004 — Fingerprint the content of changed paths in the Git baseline

**Status:** Accepted (decided by the maintainer, 2026-12-28).
**Resolves:** the defect in `docs/audits/git-baseline-audit.md`.

## Context

The Git baseline fingerprints HEAD, `git status --porcelain` and `git ls-files`. Status names each changed
path and its state, not its content. A path already dirty at baseline time that is edited again with
different content keeps the same status line, so the promotion gate did not block. Verified with real git
in the source's behaviour (two scenarios, both `drift: false`).

## Decision

Add a fourth component to the fingerprint: a digest of every path named by status, including both sides of
a rename. Each path contributes its current state:

- regular file: sha256 of content and the owner execute bit;
- symbolic link: sha256 of the target;
- directory (for example a nested repository): `D`;
- missing: `X`.

Paths are sorted and hashed as one value. Ignored paths never appear in status, so they remain outside the
fingerprint, consistent with ADR-0002.

## Consequences

- Two fixture scenarios are declared divergences from the source (`untracked-content-changed-while-dirty`,
  `tracked-modified-again-while-dirty`): source `false`, canonical `true`.
- Every dirty tree gets a different fingerprint, so baselines captured before this change report drift once.
  Re-capture on upgrade.
- Cost: each changed path is read once per gate evaluation. On very large dirty trees this is the main
  added cost. Not measured here.
- Renames and copies: the origin path is covered, which status alone does not name as a changed file.

## Verified by

- `tests/test_git_baseline_parity.py`: 12 scenarios from real git, with the two declared divergences.
- Tests for same-content rewrite (not drift), second edit (drift), deletion of a dirty untracked file (drift),
  rename origin coverage, and HEAD movement (drift).
- Mutation: removing the digest from the payload fails 2 tests.
- `make verify` passes.
