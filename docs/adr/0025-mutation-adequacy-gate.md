# ADR-0025: Port the mutation adequacy gate and its simple provider (fail-closed where the source is fail-open)

Status: accepted. The source defects below are reproduced with the source's own code, so they are evidence, not opinion.
They should be reported upstream before the source repositories are archived.

## Scope

- `src/smag_rex/mutation_adequacy.py` ports `mutation-adequacy.mjs`: `run_mutation_adequacy_gate`, `hash_directory`, and
  the provider base class.
- `src/smag_rex/simple_mutation_provider.py` ports `simple-mutation-provider.mjs`: a text-level operator replacement for
  `===`, `!==`, `true`, `false` in `.js`/`.mjs` files.

## Defects confirmed in the source (run on Node 24 with controlled workspaces)

| Scenario | Source | Why | Port |
| --- | --- | --- | --- |
| acceptance command does not exist | `EXECUTED_PASS` | `runRelevantAcceptance` returns `false` on any error; `false` means "killed" | `BLOCKED` (D-MUT-2) |
| no acceptance target configured | `EXECUTED_PASS` | the provider throws; the gate's `catch` counts the mutant as killed | `BLOCKED` (D-MUT-2) |
| mutation application throws | killed | same `catch` | `BLOCKED` (D-MUT-2) |
| scratch copy fails (dangling symlink) | throws out of the gate | the copy is outside the `try` | `BLOCKED` (D-MUT-5) |
| two directories with mutations | 4 mutations | the "limit of 2" returns only from the current directory scan | at most 2 (D-MUT-1) |

The first three are fail-open. A repository whose acceptance command is misconfigured reaches `EXECUTED_PASS` with no
usable test run. AGENTS.md rule 3 forbids this: unexecuted evidence is never PASS.

## Other declared differences

- D-MUT-3: directory entries are sorted by code point; the source uses `localeCompare` and `readdir` order. Hashes are
  compared only within a run.
- D-MUT-4: mutation ids are `mut-<index>`; the source uses `Date.now()`, which makes evidence non-reproducible.
- Positions are code-point offsets. They equal the source's UTF-16 offsets only for BMP-only text.
- Limitation kept on purpose: the provider matches inside comments and identifiers (`trueValue`). Equivalent mutants
  count as survivors, so `EXECUTED_FAIL` can be a false alarm. This is not a claim of adequacy.

## Evidence

- `tests/fixtures/mutation_gate_parity.json`: 13 scenarios recorded from the source (`tests/fixtures/mutation_generators/`),
  covering off, missing configuration, no provider (required and optional), zero mutations, survivors, killed mutants,
  the three fail-open cases, the cap, `maxMutations`, comment and identifier matches, `.git`/`node_modules` exclusion,
  dangling symlink, and directory order.
- `tests/test_mutation_gate_parity.py` (4 tests): scenario replay, cap across the workspace, `hash_directory`
  exclusions and change detection, and a contamination test (a provider that writes into the target is BLOCKED).
- Mutations on scratch copies, all detected: cap removed (3 failures), fail-open on accept (2), missing target counted
  as killed (1), spawn error counted as killed (1), reversed order (2), `node_modules` scanned (1).

## Defect found in the test while doing this

The first version of the replay returned from the test method at the first divergence, so every later scenario was
skipped. Two mutations passed for that reason. The replay now uses `continue`, and the cap check applies to every
scenario, not to a table of exceptions. The mutation runs found this; the clean run alone did not.

## Limits

- Only the POSIX path is covered. `node_modules` linking uses a symlink on every platform; the source's Windows
  junction behaviour is not reproduced.
- The acceptance timeout kills the process by timeout and counts as killed, as the source does. A hung test therefore
  counts as a kill. This is recorded here, not changed.
- Output buffering limits of Node's `execFile` (1 MB) are not reproduced.
