# ADR-0013: Port the capability boundary; stop the command's process group on timeout or abort

Status: accepted. One declared divergence (command timeout and abort). The boundary is the authority for file access in
the embedded runtimes (OpenHands, mini-SWE and native), so G3 depends on it.

## Scope

`smag-governance/src/capability-boundary.mjs`: contained file operations (list, read, write, replace, search), command
execution, the fail-closed network capability, and the command environment filter.

## Declared divergence: timeout and abort stop the whole command

Measured on the source: `runCommand("sh", ["-c", "sleep 31.337 & wait"], 200)` returns `kind: timeout` after about
200 ms, and the `sleep` keeps running afterwards. The source kills only the direct child. The timeout is reported, but
the command's own descendants are not stopped (same class of defect as ADR-0009).

The port starts the command in its own session and terminates the process group on timeout or abort. Parity fixture:
`run-timeout-descendant` records the source value (1 descendant alive); the test asserts 0 alive and that the call
returns within 5 s (mutation: terminating only the direct child makes the call wait about 31 s and fails the test).

## Other decisions

- Path policy is checked on the real path, so a symlink with an allowed name that points to a denied file is denied for
  read, write and replace. The write path also checks the real location of files that do not exist yet, including new
  files inside a symlinked directory.
- Error texts follow Node (`ENOENT: no such file or directory, realpath '<path>'`), because they reach the agent as tool
  results.
- Directory listing uses an ICU-like order for ASCII names; search uses byte order (libuv's sorted readdir).

## Evidence

- 56 recorded scenarios (55 parity and 1 divergence); 56 tests pass. Covered: symlinks inside and outside the root
  (read, list, write, replace, new files), policy deny, policy override, default deny, path escapes, text limits, CRLF
  line handling, environment filter, network fail-closed, pre-aborted command.
- Mutations (scratch copies), each detected: containment check disabled; real-path read check removed; real-path write
  check removed; new-file real-path check removed; process-group kill replaced by a direct-child kill; sensitive
  environment filter removed.

## Limits, stated plainly

- A descendant that leaves the process group (for example by starting its own session) is not stopped.
- `search` uses Python `re` syntax; JavaScript `RegExp` differs for some patterns. Not covered by the fixture.
- Listing order matches ICU only for ASCII names; punctuation order may differ.
- Text limits count UTF-16 units, as in JavaScript. Lone-surrogate handling is covered only by the `surrogatepass`
  encoding, not by a recorded case.
