# Migration gate status (ADR-0001 G1–G5), measured

Measured in this session on the source repositories as checked out at `/home/user/smag` and
`/home/user/smag-rex`. Each number lists the command that produced it so it can be repeated. Labels follow
AGENTS.md: PASS, GAP, UNKNOWN_EXTERNAL, NOT_APPLICABLE. Nothing here is promoted to PASS by implementation alone.

## G2 — source baselines reproduced

| Suite | Command | Result | Notes |
| --- | --- | --- | --- |
| smag governance (Node 24.24) | `cd packages/smag-governance && env -u GH_TOKEN -u GITHUB_TOKEN node --test test/*.test.mjs` | 775 run, 775 pass | Clean environment. |
| same, ambient token present | `node --test test/*.test.mjs` with `GH_TOKEN` and `GITHUB_TOKEN` set | 775 run, 774 pass, 1 fail | `github-operator.test.mjs` "credentials exchange JWT…": the operator uses the ambient token and gets `401 Bad credentials` instead of the expected App-token exchange. Environment-dependent, not a code defect. |
| smag-rex governance files | `PYTHONPATH=src pytest tests/test_smag_rex_*.py` (venv with runtime and dev deps) | 37 pass, 2 skipped | Reproduces the ADR-0001 "37/39" baseline. |
| smag-rex whole suite | `PYTHONPATH=src pytest tests` | 102 pass, 21 fail, 2 skipped, 1 xfail | See breakdown below. |

ADR-0001 recorded the smag baseline as 773/775. The two failing cases in that record were not identified at the time.
Current evidence: the only failure is the ambient-token case above, so the earlier 773 figure is not reproduced in a clean
environment.

### smag-rex whole-suite breakdown

- 15 failures in `tests/test_execution.py` depend on the terminal type. With `TERM=dumb` all 49 execution tests pass;
  with `TERM=xterm` 15 fail, each with extra `\r\n` in `output` (e.g. `'\r\n\r\nhello…'`). The local runtime
  (`src/swerex/runtime/local.py`) relies on pty echo behaviour (see the comment near `stty -echo`). This is an
  operational defect for any user whose terminal sets `TERM` to a non-dumb value. It is recorded here as an open risk
  for the SWE-ReX runtime port; it is not fixed yet.
- 6 failures need external services that this container does not have: Docker (2), Fargate with no AWS region (2),
  Modal with no token (2). These are UNKNOWN_EXTERNAL for this session.

## G2 — smagx side

- `make verify`: 318 tests OK, 1 skipped (CLEANUP_WARNING). These are parity tests for the ported modules, not
  copies of the source suites. G2 requires "equivalent test suites at least as strong"; ported modules cover part of
  the 775 Node tests and none of the smag-rex whole suite. Equivalence is **GAP**.
- Real executors (Codex, OpenCode, OpenHands, mini-swe-agent, SWE-agent) are not run. Each needs its binary and a
  model credential. Status: **UNKNOWN_EXTERNAL**.

## G1 — capability coverage

Ported on POSIX with parity evidence: capability boundary, MCP loopback, runtime adapters, mini-SWE broker and
provider, Codex isolation and probe, OpenCode probe, runtime rebuild, Windows invocation logic (not wired), readiness
barrier, retry budget and no-progress, supervisor decisions (ADR-0022), git workspace operations (ADR-0023).

Not ported (**GAP**): `supervise.mjs` core (isolation, provenance, evidence packaging, mutation adequacy, approval,
executor harness), `supervise-retry.mjs`, `supervisor-session.mjs`, mission state and runner, release gate, evidence
package, benchmarks, smag-core, GitHub modules, smag-rex SWE-ReX runtime (including the TERM dependency above).

## G3 — protected paths, redaction, base drift

Tests exist for each: `test_path_policy.py`, `test_secret_redaction.py`, `test_base_drift.py`,
`test_git_baseline_parity.py`, `test_git_workspace_parity.py`. The integration point that decides whether a promotion
is allowed (inside the supervise loop) is not ported, so the end-to-end behaviour is not verified. **Partial**: module-level PASS,
integrated behaviour GAP.

## G4 — smag-rex baseline identity

Decision for the user: promote the baseline `afaa0b9…` or not. **UNKNOWN_EXTERNAL** until decided.

## G5 — harness and unit tests

- `python scripts/harness.py`: `LOCAL_GAPS=1` (licence OSPS-LE-03.01 is a GAP, a user decision).
- `python -m unittest discover -s tests -v`: 318 OK, 1 skipped.

## Reproduction

Node suite: as above, Node 24 at `/opt/node24/bin/node`.
smag-rex: `python3 -m venv V && V/bin/pip install fastapi uvicorn requests aiohttp "pydantic>=2" pexpect bashlex
python-multipart rich pytest pytest-asyncio boto3 "modal>=1.0" daytona "daytona-sdk>=0.21"`, then
`PYTHONPATH=src V/bin/python -m pytest tests` in the smag-rex checkout (the environment variable `TERM=dumb` gives the
execution-test result described above).
