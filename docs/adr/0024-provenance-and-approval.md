# ADR-0024: Port execution provenance and durable approval grants

Status: accepted for the deterministic parts. The environment probes are injected and tested against this machine, not
against the source's probe values. The supervise loop that calls these modules is not ported yet.

## Scope

- `src/smag_rex/provenance.py` ports `provenance.mjs`: `hash_structured` (the canonical string of `stableStringify`),
  `sanitize_acceptance`, `sanitize_runtime_policy`, the optional-string helpers, `command_identity`, and
  `create_execution_provenance` with injected probes. Real probes: `probe_commit`, `probe_version_line`,
  `hash_file_if_present`, `environment_profile`, `hash_harness_sources`.
- `src/smag_rex/approval.py` ports `approval.mjs`: `create_approval_context`, `evaluate_durable_approval`,
  `build_approval_grant`, `approval_binding_id`, and the date parser it needs (`js_date_parse`).

## Evidence

- `tests/fixtures/provenance_structured_parity.json`: 63 rows from the source: 29 `hashStructured`, 18
  `sanitizeAcceptance`, 16 `sanitizeRuntimePolicy`. Covers `undefined` inside objects and arrays, `NaN`/`Infinity`/`-0`,
  lone surrogates, UTF-16 key order (BMP versus astral), integers beyond the safe range, `hashStructured(undefined)`
  throwing, and the argument-shape traps (trailing newline, UTF-16 length of astral text, `null`/`undefined` elements).
- `tests/fixtures/provenance_full_parity.json`: 3 full records from the source with its real probes. The port is given the
  source's probe values and must reproduce every field except the environment fingerprint, and the fingerprint must
  equal the source's when the source key name is used (see D-PROV-2).
- `tests/fixtures/approval_parity.json`: 55 rows: 10 context, 38 evaluate, 5 grant, 2 binding; 7 rows are source throws
  (blank identity, non-finite or string `now`, missing context, promotion without diff). Covers each branch of
  `evaluateDurableApproval` and the mismatch order.
- `tests/test_provenance_parity.py` (10 tests), `tests/test_approval_parity.py` (4 tests).
- Mutations on scratch copies, all detected: provenance (undefined-member as empty, NaN as `NaN`, code-point key order,
  regex `$` anchor, code-point length, basename without trailing-slash strip); approval (future check inclusive, expiry
  strict, `required` truthy instead of `=== true`, day limit 28, promotion diff not compared, identity not trimmed).

## Declared divergences

- **D-PROV-1** The harness source hash covers this package's `.py` files and `pyproject.toml`; the source hashes its
  `.mjs`/`.py` files and `package.json`. Same algorithm, different bytes by design.
- **D-PROV-2** `environment.nodeVersion` is named `environment.runtimeVersion` and holds the Python version. Because the
  field name is part of the hashed record, the environment fingerprint differs from the source's for the same
  probe values. The test shows the difference is exactly this key name.
- **D-PROV-3** `arch` is `platform.machine()` (for example `x86_64`), not Node's `x64`.
- **D-APP-1** `Date.parse` is reproduced for the ECMAScript Date Time String Format only. Other strings yield NaN and
  BLOCK. The source accepts them: for example `Tue, 30 Dec 2025 00:00:00 GMT` (fixture `ev-dateparse-rfc2822`: source
  APPROVED, port BLOCK) and `2025-12-31 00:00:00Z` (asserted in tests). Fail-closed: a grant that the port cannot
  read is refused, never approved.
- **D-APP-2** Date-time strings without an offset use the host's local time, as the source does. The fixture was recorded
  on a UTC host; its row is skipped on hosts with a non-zero offset.

## Limits

- Probes run real commands with a 3-second timeout. A slow or missing `git` or `npm` yields `NOT_CONFIGURED`, as in the source.
- `approved_at` default in `build_approval_grant` uses the current time in the same format as `toISOString`
  (millisecond precision), but it is not in the fixtures because it is time-dependent.
- Non-finite `now` and non-string `now` throw, as in the source. Date objects cannot cross the fixture boundary and
  are not tested.
