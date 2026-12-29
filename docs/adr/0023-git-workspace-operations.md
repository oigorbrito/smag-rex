# ADR-0023: Port git.mjs workspace operations (baseline index, snapshot backup, promotion, restore)

Status: accepted for POSIX paths. The Windows branch of `copyWorkspaceTree` is **not** ported and raises
`NotImplementedError` on `win32` rather than falling back silently. Windows behaviour is UNVERIFIED.

## Scope

`src/smag_rex/git_workspace.py` ports `git.mjs` except `getGitBaseline`, which already lives in
`git_baseline.py` (ADR-0004). It covers:

- `listChangedFiles`, including the per-staging baseline index map consumed once.
- `createWorkspaceBaselineIndex`, `listChangedFilesAgainstBaselineIndex` (`GIT_INDEX_FILE`, read-tree HEAD, add -f -A).
- `parsePorcelainStatusZ`, `buildLocalCloneArgs`, `summarizeChanges`.
- `backupDirectory`: exact copy for `smag-backup-*`; bounded Git snapshot (local clone, detached checkout,
  tracked-path materialisation, non-ignored untracked files) for Git workspaces; plain tree copy otherwise.
- `applyPromotion` (deletes, then renames, then add/modify/untracked), `restoreDirectory`, `copyWorkspaceTree` (POSIX).

## Evidence

The source runs on real Git 2.43.0 repositories created in temporary directories, with the generator in
`tests/fixtures/git_generators/gen-git.mjs` (Node 24, the source's `git.mjs` imported directly):

- `tests/fixtures/git_workspace_scenarios_parity.json`: 15 scenarios with recorded results and final source and
  destination trees (file hashes, modes, symlink targets, `.git` presence). Covers clean, mixed, staged rename and
  add, non-repository, index baseline before and after an edit, ignored `node_modules` excluded from the baseline
  and from the snapshot, exact `smag-backup-*` copy including ignored files, symlink preservation, deleted tracked
  files, origin copied or removed, promotion ordering, restore replacement, and Linux tree copy.
- `tests/fixtures/git_workspace_pure_parity.json`: 15 rows for the parser (renames consuming two records, copy
  classified as added, `AD` as deleted, backslash normalisation, missing rename target, no trailing NUL), clone
  arguments, and change summaries.
- `tests/test_git_workspace_parity.py` (2 tests). The scenario test rebuilds each workspace from the same declarative
  steps, runs the same actions, and compares results and both trees.

Mutations, applied to a scratch copy, were detected:

| Mutation | Result |
| --- | --- |
| baseline index not consumed after the first listing (state leak) | 1 failure |
| rename branch removed from status classification | 4 failures |
| untracked listing without `--exclude-standard` (ignored files enter the snapshot) | 1 failure |

## Decisions and divergences

- `listChangedFiles` reads the module-level baseline map exactly as the source does, and removes the temporary
  index directory in a `finally`. A second call on the same root uses `git status` again.
- `restoreDirectory` and promotion use `shutil.copytree(symlinks=True)` and `os.symlink` with the verbatim target,
  matching `fs.cp(verbatimSymlinks: true)`. Timestamps are not preserved, as in the source.
- `copyWorkspaceTree` on Windows is refused. The source's junction and deferred dependency-link logic is recorded as
  a gap, not approximated.
- Git output is decoded as UTF-8 with replacement, through the same `run_process` used by the rest of the port.
  Byte-level filenames that are not valid UTF-8 are not covered.

## Limits

- Only Git 2.43.0 was exercised. Other Git versions may differ in porcelain or index output.
- Repositories are small (under ten files). Large trees and performance are not measured here.
- Durability and atomicity (fsync, rename-based swaps) were not examined in either implementation; no claim is made.
- The source defect recorded in `docs/audits/git-baseline-audit.md` is unchanged by this port.
