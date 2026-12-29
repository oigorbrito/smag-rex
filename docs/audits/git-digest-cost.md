# Cost of the content digest in the Git baseline

Date: 2026-12-28. Machine: 4 CPUs, Linux, Python 3.13.18, git 2.43.0. Measured with
`scripts/bench_git_digest.py`; raw output in the two JSON files next to this document.

## Results (median of 5 runs, warm page cache)

| Workload | Dirty paths | Dirty data | Source inputs only | Full canonical capture | Digest alone | Ratio |
|---|---|---|---|---|---|---|
| Large files: 3000 tracked + 2000 untracked, 64 KiB each | 5,000 | 219 MiB | 0.77 s | 1.47 s | 0.68 s | 1.9x |
| Many small files: 15000 tracked + 5000 untracked, 1 KiB each | 20,000 | 19.5 MiB | 0.21 s | 0.60 s | 0.38 s | 2.9x |

"Source inputs only" is the cost the gate already paid: `rev-parse`, `status` and `ls-files`.

## Reading

- With large files the digest is bound by reading bytes: about 320 MiB/s here, with the page cache warm.
- With many small files it is bound by per-path overhead: about 19 µs per path. The digest makes three
  filesystem calls per path (`islink`, `isfile`, `isdir`) plus `stat` and `read`. A single `lstat` per path
  would remove most of that. Not applied; a measured candidate for a later change.
- In both cases the added cost is roughly one extra pass over the dirty set. For a promotion gate that runs
  once per attempt, this is small compared with running the executor. That comparison is a reasoned estimate,
  not measured here.

## Limits of this measurement

- One machine, sample of 5 runs, warm page cache. A cold cache (disk reads) would be slower and was not measured.
- Absolute numbers are machine-specific. Compare ratios, not seconds.
- The benchmark does not measure a gate evaluation end to end (executor, promotion); it measures the baseline only.
- No repository of real size was used. The workloads are synthetic, built from random bytes.

## To reproduce

    python scripts/bench_git_digest.py --tracked 3000 --untracked 2000 --size-kb 64 --runs 5
    python scripts/bench_git_digest.py --tracked 15000 --untracked 5000 --size-kb 1 --runs 5

## After replacing three checks with one `lstat` per path

Same workloads and parameters. Raw results: `git-digest-cost-*-after-lstat.json`.

| Workload | Digest alone before → after | Full capture before → after | Ratio before → after |
|---|---|---|---|
| Large files (5,000 paths, 219 MiB) | 0.68 s → 0.65 s | 1.47 s → 1.42 s | 1.9x → 1.8x |
| Many small files (20,000 paths) | 0.38 s → 0.32 s | 0.60 s → 0.54 s | 2.9x → 2.4x |

Reading: the gain on many small files is about 16% of the digest, smaller than the per-call overhead estimate
suggested. The remaining per-path cost is opening, reading and hashing each file, which one `lstat` does not
remove. The gain on large files is within run-to-run noise, as expected for a byte-bound workload.
Equivalence with the previous checks is tested for regular, executable, symlink, broken symlink, directory and
missing paths (`ContentDigestEquivalenceTests`).
