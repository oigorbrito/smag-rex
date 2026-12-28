# ADR-0003 — Track the execute bit in base drift

**Status:** Accepted (decided by the maintainer's delegation, 2026-12-28).
**Amends:** ADR-0002, which recorded file mode as a known limit. That limit is closed for the execute bit only.

## Context

ADR-0002 adopted `supervise.mjs` semantics as canonical. Those semantics do not fingerprint file mode, so
`chmod +x` on a script is not drift. A promotion gate that lets an executable script change permission
without blocking is a gap.

The Git baseline (`git.mjs`) does not hash modes itself, but its fingerprint is built from
`git status --porcelain`. With `core.filemode` enabled (the default on Linux), `git status` reports a mode
change only for the execute bit. Other permission bits are not modelled by Git.

## Options considered

1. **Keep the limit.** Matches the source exactly, but leaves a known bypass.
2. **Track the full mode (`st_mode & 0o777`).** Stricter, but `umask` differences between machines would
   create false drift, and Git would not agree with it.
3. **Track the owner execute bit only.** Closes the bypass, matches what the Git gate sees, avoids umask noise.

## Decision

Option 3. Each file entry gains a trailing field: `F <path> <size> <sha256> <exec>`, where `exec` is `1` if the
owner execute bit is set, else `0`. Other permission changes remain non-drift, consistent with Git.

## Consequences

- Two fixture scenarios are intentional divergences from the source, each marked with a `divergence` field:
  `chmod-owner-exec-added` and `mode-change-only`. Both record the source value and the canonical value.
- Hashes change for every tree. Hash values are not compared in parity tests, so this is not a test regression,
  but any stored baseline from before this change will report drift once. Re-capture baselines on upgrade.
- Windows: permission bits are not meaningful there. The execute bit reads as set only when the platform reports it;
  this is recorded here as a limit, not verified on Windows.
- The source repository (`smag`) is not changed. Its `supervise.mjs` still does not track mode, so the two
  implementations now differ on purpose until the source is updated.

## Verified by

- `tests/test_base_drift.py::ExecuteBitTests`: adding and removing owner execute is drift; other permission
  changes are not.
- Mutation: dropping the execute bit from the fingerprint makes 3 tests fail.
