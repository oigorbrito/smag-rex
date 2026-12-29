# ADR-0020: Port the executor readiness barrier and executable resolution

Status: accepted for the behaviour that runs here. Not verified: a real `--version` run of Codex, OpenCode or agy (G2,
UNKNOWN_EXTERNAL; none is installed in this container).

## Scope

`startup-readiness.mjs`: `createExecutorReadinessProbe` and `resolveExecutable`, ported as
`src/smag_rex/startup_readiness.py`. The barrier depends on `runProcess`; the port takes it as an injectable callable and
its default adapts the request shape to `process_runner.run_process` (POSIX only; see ADR-0019 and ADR-0006).

## Evidence

- `tests/fixtures/startup_readiness_parity.json` (38 rows): 22 probe rows, each with the stubbed process result and the
  request the source sent to its runner; 16 `resolveExecutable` rows (POSIX PATH, slash and extension direct paths,
  Windows PATHEXT order and custom values, `Path` versus `PATH`). Workspaces are real directories under the test.
- `tests/test_startup_readiness_parity.py` (4 tests).
- Mutations, each detected: workspace directory check removed (2 failures); `readinessEnv` precedence removed (1);
  PATHEXT `.PS1` priority removed (1); failure detail order stderr-before-stdout removed (1). Two first attempts did not
  detect their mutations because the fixtures did not exercise them (a lowercase `.cmd` never matched the uppercase
  lookup; no failure row had both streams). Both fixtures were corrected and the mutations re-run.

## Declared divergence (ADR-0020-D1)

- Source: `KNOWN_VERSION_ARGS[executorId]` is a plain-object lookup. An id such as `constructor` or `toString` finds a
  prototype property, is treated as known, and the process runs with a function as its arguments. The recording keeps
  this (`calls[0].args = "<function>"`).
- Port: only the module's own table is consulted. Such ids fall back to resolution only, which is the source's own rule
  for unknown executors.

## Decisions and limits

- JavaScript `undefined` fields are absent from the recording; a `None` in Python is treated as absent only when the
  recording omits the key. A `null` (for example an empty version line) is kept, so `null` and `undefined` remain
  distinct in the comparison.
- Workspace errors use the Node text (`ENOENT: no such file or directory, stat '<path>'`) for a missing path; other
  errors use the host's text. The source's full error table is not reproduced.
- The readiness check runs the same command the task would run, through the process runner. The probe proves the
  command starts and prints a version; it does not prove that the executor completes a task.
