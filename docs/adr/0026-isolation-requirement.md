# ADR-0026: Port the isolation requirement gate

Status: accepted. The gate is ported exactly; the trust model is recorded below rather than changed.

## Scope

`src/smag_rex/isolation.py` ports `isolation.mjs`: `prepare_isolation_execution`, `evaluate_isolation_requirement`,
`normalize_requirement`, the native provider, and the attestation sanitiser.

## Evidence

- `tests/fixtures/isolation_parity.json`: 33 rows from the source (`tests/fixtures/isolation_generators/`): invalid
  requirements (non-object, non-boolean `required` and capabilities, empty or non-string provider), not required,
  required without capability, the native provider (blocked for filesystem, credentials and network), explicit `null`
  provider versus a missing argument, provider without `prepare`, `prepare` throwing an `Error` and a non-`Error`
  value, no runtime, blank and non-string command, provider mismatch, partial capabilities, truthy-but-not-`true`
  capabilities, `CODE_CONFIRMED` versus `EXECUTED`/`MEASURED` evidence, missing evidence class, missing attestation,
  and PASS returning the prepared runtime.
- `tests/test_isolation_parity.py` (4 tests). Six source-faithful mutations were detected: `CODE_CONFIRMED` counted as
  strong, truthy capabilities, provider mismatch ignored, explicit `null` provider using the default, capabilities without
  `required` not enforced, and an empty provider id replaced by a fallback.

## Decisions

- JavaScript `??` is used where the source uses it. An empty string provider id is kept (`""`), not replaced by
  `NOT_CONFIGURED`. This was the first defect caught in the port during review, before fixtures were recorded.
- Keys the source leaves `undefined` (`reason`, `attestation`, `expiresAt`) are omitted, so the JSON form matches the
  source. The first parity run caught the `reason` case.
- The default provider applies only when the argument is missing. An explicit `null` yields `NOT_CONFIGURED`, as in the source.

## Trust model (not changed by this port)

The gate trusts the provider's attestation. A provider that claims `EXECUTED` with all capabilities true passes the
gate without the gate measuring anything. The source's own comment says the decision depends on "executed/measured
evidence", but nothing in this module produces that evidence. Making a capability claim verifiable is outside this
port; the gate must not be described as enforcing isolation on its own.

## Declared divergence

- D-ISO-1: a provider is any object with `id` and an async `prepare`, or a dict with the same keys. The fixtures use
  dicts. Other JavaScript-only shapes (class instances with prototype methods) are not separately tested.
