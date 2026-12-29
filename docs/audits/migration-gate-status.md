# Migration gate status (ADR-0001 G1–G5), measured

Measured in the maintenance pass before release, on `smag-rex` branch `claude/stoic-allen-xepp7w` and on the source
checkouts `/home/user/smag` (Node 24) and `/home/user/smag-rex`. Each number lists the command that produced it.
Labels follow AGENTS.md: PASS, GAP, UNKNOWN_EXTERNAL, NOT_APPLICABLE. Nothing here is promoted to PASS by
implementation alone. This file supersedes the earlier measurement; the earlier 773/775 smag figure is not reproduced.

## G2 — source baselines

| Suite | Command | Result | Notes |
| --- | --- | --- | --- |
| smag governance (Node 24) | `cd packages/smag-governance && env -u GH_TOKEN -u GITHUB_TOKEN node --test test/*.test.mjs` | 775 run, 775 pass, 0 fail, 0 skipped | Re-measured in this pass in a clean environment. The earlier "774 pass with ambient token" result is an environment effect, not a code defect (github-operator test). |
| old-rex governance files | `PYTHONPATH=src pytest tests/test_smag_rex_*.py` | 37 pass, 2 skipped (earlier measurement) | Not re-measured in this pass. |
| old-rex whole suite | `PYTHONPATH=src pytest tests` | 102 pass, 21 fail, 2 skipped, 1 xfail (earlier measurement) | Not re-measured in this pass. Breakdown below stands from the earlier run. |

old-rex breakdown (earlier run): 15 failures in `tests/test_execution.py` depend on the terminal type. With
`TERM=dumb` all execution tests pass; with `TERM=xterm` they fail with extra `\r\n` in output. The local runtime relies on
pty echo behaviour. This is an operational risk for the SWE-ReX port and is not fixed. Six failures need Docker, Fargate
and Modal credentials; UNKNOWN_EXTERNAL here.

## G2 — smag-rex side

- `make verify`: 376 tests, `OK (skipped=1)`. The skip is `CLEANUP_WARNING` (ADR-0009), which is not reproducible as root.
- Parity replays cover the ported modules; they are not copies of the source suites. G2 requires equivalent suites at
  least as strong, so equivalence is **GAP** for the whole source test set (775 Node tests and the old-rex suite).
- Real executors (Codex, OpenCode, OpenHands, mini-swe-agent, SWE-agent) are not run: each needs its binary and a model
  credential. **UNKNOWN_EXTERNAL**.
- Static analysis: `pyflakes src tests scripts` reports no findings (run in this pass).

## G1 — capability coverage

Ported with parity evidence (POSIX): capability boundary, MCP loopback, runtime adapters, mini-SWE broker and provider,
Codex isolation and probe, OpenCode probe, runtime rebuild, Windows invocation logic (not wired), readiness barrier,
retry budget and no-progress, supervisor decisions (ADR-0022), git workspace (ADR-0023), provenance, approval, mutation
adequacy, isolation requirement (ADR-0024 to ADR-0026), evidence package and executor harness (ADR-0027), the supervise
orchestration (ADR-0028), bounded retry and REPLAN (ADR-0029), the supervisor session (ADR-0030), mission state (ADR-0031),
and the mission runner with operator config (ADR-0032).

Ported since this record (ADR-0034, parity-tested, no production caller yet): the release gate (`release-gate.mjs`) and
the supervised push (`supervised-push.mjs`).
Ported since this record (ADR-0035): the mini-SWE and SWE-agent runtime adapter composition (fixture-tested with scripted
bridges; real runs UNKNOWN_EXTERNAL). The SWE-agent adapter is bound to `SweAgentHost` and tested end to end with the
stand-in entry point (ADR-0036).
The SWE-agent runtime specification (versions, managed paths, Python selection, minimum version) is ported with parity
evidence (ADR-0037). Its defaults are not yet wired into `SweAgentHost` (GAP).
The mini-SWE runtime specification is ported the same way (ADR-0038). Its defaults are not wired into `MiniSweHost` (GAP).

The `SweAgentHost` defaults now follow the donor's process bridge (ADR-0039).

The operational selection and adapter assembly of `smag-core.mjs` are ported (ADR-0040). Executor discovery (`discoverExecutors`, all probes, resolve/select) is ported and tested against donor
output with committed fake binaries (ADR-0041).

The CLI run path is ported and compared end to end with the donor's real `main` (ADR-0042): `run`, task text,
`agents`, `--json`, dry run, the retry and budget flags, and the no-READY path (18 scenarios). `loadConfig` and the
profiles are ported (no `init`). Not ported: `init`, `doctor`, `reproduce`, `issue`, `pr`, `github`, `mission` and
`--version`; each answers exit 70 with a message. Running the real executors is UNKNOWN_EXTERNAL. The CLI `main()` and
the CLI-only helpers are not (GAP). The donor's defaults were confirmed by reading its
source, not by executing it.

Not ported (**GAP**): the GitHub mission intake (`github-mission-intake.mjs`; network-dependent, its live behaviour is
UNKNOWN_EXTERNAL), benchmarks, smag-core and GitHub modules, the Windows taskkill kill tree, worktree
isolation, the `smag.mjs` supervisor CLI, and the old-rex SWE-ReX runtime (including the TERM dependency above).

Source defects preserved for parity and to be reported upstream before `old-smag` is archived (not fixed in the port):
- D-MR-1: `mission-runner.mjs` assigns `wu.result` / `wu.warnings` after saving; the next save fails with
  `Unknown schema key in Work Unit`.
- Earlier list in ADR-0010, ADR-0015, ADR-0016, ADR-0020, ADR-0025 and ADR-0026 (see those records).

## G3 — protected paths, redaction, base drift

Module tests exist for each (`test_path_policy.py`, `test_secret_redaction.py`, `test_base_drift.py`,
`test_git_baseline_parity.py`, `test_git_workspace_parity.py`). The promotion decision inside the supervise loop is now
ported (ADR-0028), so the integrated path is covered by scripted parity. Real promotion on a real target is not run.
**Partial**: module-level PASS; integrated behaviour with real executors GAP.

## G4 — old-rex baseline identity

Decision for the maintainer: promote baseline `afaa0b9…` or not. **UNKNOWN_EXTERNAL** until decided.

## G5 — harness and licence

- `python scripts/harness.py`: `LOCAL_GAPS=1`. The licence (OSPS-LE-03.01) is a GAP; only `LICENSE-SELECT.md` exists.
  Selecting the licence is a maintainer decision.
- Hosted settings (MFA, branch protection, collaborator permissions) are UNKNOWN_EXTERNAL.
- CI workflow `.github/workflows/verify.yml` is pinned to Python 3.13 in this pass; a CI run has not been observed, so
  CI results are UNKNOWN_EXTERNAL until one is recorded.

## Reproduction

- Node suite: `cd /home/user/smag/packages/smag-governance && env -u GH_TOKEN -u GITHUB_TOKEN /opt/node24/bin/node --test test/*.test.mjs`
- smag-rex: `make verify` (Python 3.13, standard library only).
- Static analysis: `python -m venv V && V/bin/pip install pyflakes && V/bin/python -m pyflakes src tests scripts`.
- Fixture regeneration: see `tests/fixtures/README.md`.
