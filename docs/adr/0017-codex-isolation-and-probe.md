# ADR-0017: Port the Codex isolation provider and the Codex executor probe

Status: accepted for the parts that run here. Not verified: a real Codex run (G2, UNKNOWN_EXTERNAL; the Codex CLI is not
installed in this container, and a run needs credentials).

## Scope

The Codex executor in the source is not one module. Its pieces are:

- `codex-isolation.mjs` — isolation provider and runtime argument shaping. Ported: `src/smag_rex/codex_isolation.py`.
- `executor-discovery.mjs`, Codex entry — the `codex --version` probe, the probe runner (5 s timeout, Windows
  `cmd.exe` shim), and the version-line helper. Ported: `src/smag_rex/executor_discovery.py`.
- `smag-core.mjs` (`codex` case) — the task argument list `["exec", task]`. Not ported in this step; it sits inside the
  executor runtime builder, which depends on the supervisor.
- `supervise.mjs` — chooses the Codex isolation provider when the request names `codex-native`. Not ported.

## Evidence

- `tests/fixtures/codex_isolation_parity.json` (31 rows): 15 `prepare` cases (non-Codex runtime, no verification,
  full verification, platform, version and provider mismatches, CODE_CONFIRMED evidence, network not proven, no
  requirement, partial requirement, flag stripping, a task token `exec` that is stripped), plus the helpers.
- `tests/fixtures/executor_discovery_codex_parity.json` (17 rows): the probe run through `PATH` against real stub
  executables in `tests/fixtures/executor_stubs/`: ready (exit 0), non-zero exit, missing, and not executable; plus the
  invocation helper (POSIX, Windows default and custom `ComSpec`/`COMSPEC`) and the version-line helper.
- `tests/test_codex_parity.py` (4 tests). Mutations, each detected: platform check removed (1 failure); task-token
  `exec` not stripped (14); non-zero exit reported as READY path removed (1); `ComSpec` env lookup removed (2).

## Decisions and semantics kept from the source

- Sandbox configuration is not evidence. A capability is granted only when a verification record is EXECUTED or
  MEASURED, matches the provider, the platform and the active Codex version, and reports PASS for that capability.
- Credentials are never a Codex capability. The process boundary owns credential minimisation.
- Every `exec` token in the existing arguments is removed, including one that is part of the task text. This is the
  source's behaviour; it is recorded, and it can drop a task word. Noted as a limit.
- Path semantics are POSIX for the runtime command name (`basename`), as Node on Linux. A Windows path is not
  recognised as Codex when run on Linux, in either implementation.

## Limits

- The Codex binary was not executed. Only stub executables were used for the probe. The probe proves the discovery
  logic, not that Codex runs a task.
- The Windows branch of the probe is checked for argument construction only; no Windows process ran.
- Exit-code and output handling of the probe use `stdout || stderr`, as the source does; a command that writes only to
  stderr on success reports that text as its version.
