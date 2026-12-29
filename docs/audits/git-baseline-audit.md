# Audit — Git baseline capture (`git.mjs` getGitBaseline)

Date: 2026-12-28. Source: `smag` at `90a8a4b`. Ported to `src/smag_rex/git_baseline.py`.

## What the source does

`fingerprint = sha256(HEAD + NUL + git status --porcelain=v1 -z --untracked-files=all . + NUL + git ls-files -z .)`.
Throws when the repository has no commits (`rev-parse HEAD` fails).

## Verified behaviour (real git, 12 scenarios, fixture `git_baseline_parity.json`)

| Scenario | Drift detected |
|---|---|
| No change | no |
| Tracked file edited (clean before) | yes |
| Untracked file added | yes |
| Staged change | yes |
| Exec bit changed | yes |
| Tracked file deleted | yes |
| `git mv` rename | yes |
| New commit (HEAD moves) | yes |
| Gitignored file added | no (by design) |
| Unborn repository | throws |
| **Untracked file content changed again, already dirty at baseline** | **no** |
| **Tracked file edited again, already dirty at baseline** | **no** |

## Defect

When a path is already dirty at baseline time, the fingerprint records its status line (`M src/a.ts`, `?? new.ts`)
but not its content. A later edit that keeps the same status leaves the fingerprint unchanged, so the promotion
gate does not block. This is the situation `BLOCKED_BASE_DRIFT` exists to catch, and it is not caught for dirty paths.

Preserved in the port, with a test that records the current behaviour (`GitBaselineKnownLimitTests`).

## Resolution

Applied in ADR-0004: the fingerprint now includes a digest of every path named by status. The two
scenarios above are declared divergences in `git_baseline_parity.json`.

## Former proposal (applied)

Include a content digest per changed path in the fingerprint, for example the sha256 of each path listed by
`git status`, or `git diff --binary` for tracked changes plus hashes for untracked files. Cost: more I/O per
gate evaluation on large dirty trees. The fix changes the fingerprint for every dirty tree, so it needs a
re-capture on upgrade, as with ADR-0003.
