# ADR-0019: Port the Windows invocation logic (process.mjs, win32 branch) as pure, tested functions

Status: accepted for the decisions that run here. Windows execution is UNVERIFIED (no Windows process was started).
This supersedes the "not ported" part of ADR-0006 for the decision logic only; ADR-0006's rule that Windows execution
needs execution evidence on Windows still applies.

## Scope

- `resolveWindowsRuntimeInvocation` — PATH lookup of `<name>.ps1` (PowerShell) and `<name>.cmd|.CMD|.bat|.BAT`
  (shell), with `Path` taking precedence over `PATH`, `SystemRoot`/`SYSTEMROOT` fallback to `C:\Windows`.
- `validateShellInvocation` — refusal of shell command and argument strings with `& | < > ^ % ! ( ) " CR LF`.
- The `win32` branch of `createProcessRunner` — `npm` to `npm.cmd`, `npx` to `npx.cmd`, `.cmd`/`.bat` suffixes to the
  shell, other commands resolved.

Ported in `src/smag_rex/windows_invocation.py`. `run_process` in `process_runner.py` does **not** call it. Wiring it in
would make the Windows branch reachable without any execution evidence, which ADR-0006 forbids. The POSIX runner is
unchanged.

## Evidence

- `tests/fixtures/process_windows_resolution_parity.json`: 19 resolution rows and 11 shell-validation rows, recorded
  from the source with a stubbed file system.
- `tests/fixtures/process_windows_runner_parity.json`: 7 rows of the `win32` branch, recorded with a recording spawn
  (command, arguments, shell flag, and the refusal for an unsafe argument with nothing spawned).
- `tests/test_windows_invocation_parity.py`: 3 tests.
- Mutations: `Path`/`PATH` order swapped (1 failure); metacharacter check on arguments removed (6); `npm` mapping
  removed (3); `.CMD`/`.BAT` uppercase shims removed (2); `.ps1` moved after the shim loop (1). The first attempt at
  the `.ps1` mutation was a no-op and was discarded; the real reordering was re-run.

## Limits

- The file system is stubbed. The tests show that the decision is correct for the stubbed layout, not that the real
  Windows file system and `cmd.exe`/PowerShell behave as the source assumes.
- Path semantics use `ntpath` (as `path.win32`). The POSIX host's `os.path.exists` is used as the default existence
  check, which is not a Windows check. Callers must pass `file_exists` on a real Windows host.
- The taskkill-based kill tree on Windows is not ported in this step.
