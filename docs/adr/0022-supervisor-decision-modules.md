# ADR-0022: Port the supervisor decision modules (completion, dispatch authority, definition validation)

Status: accepted for the decision functions. The supervise loop (`supervise.mjs`, `supervise-retry.mjs`,
`supervisor-session.mjs`) is **not** ported. Its dependencies are git baseline and promotion (`git.mjs`), isolation,
provenance, evidence packaging, mutation adequacy and approval; they need repository and process I/O and are the next
block of G1.

## Scope

- `supervisor-completion.mjs` — decides whether a PASS from the executor is backed by evidence (material promoted change,
  or deterministic acceptance), with explicit read-only and dry-run modes. `apply` converts an unsupported PASS into
  `UNSATISFIED`, and keeps an upstream non-PASS decision.
- `supervisor-authority.mjs` — capability allowlist (`evaluateCapabilityGrant`), child grants that are subsets of the
  parent (`deriveChildCapabilityGrant`), the budget gate resolution (`resolveBudgetGate`), and dispatch authority.
- `supervisor-build-validation.mjs` — validates a supervisor definition before any run: workspace, runtime, executor
  readiness, policy shape, acceptance commands and environment policy.

Ported in `src/smag_rex/supervisor_decisions.py`.

## Evidence

- `tests/fixtures/supervisor_completion_parity.json` (24 rows), `supervisor_authority_parity.json` (34 rows: 25 dispatch,
  6 budget gates, 3 child grants), `supervisor_build_validation_parity.json` (27 rows: 20 errors compared by name,
  message, kind and field; 7 accepted definitions compared in full).
- `tests/test_supervisor_decisions_parity.py` (3 tests). The dispatch rows pass the grant as the source's
  `capabilityGrant` key. The first version of the generator passed `grant`, which the source silently ignores; the
  rows were regenerated before any comparison.
- Mutations: default completion mode removed (20 failures); default evidence status changed (39); overlap check moved
  after the missing-capability check (4); raw-budget detection bypassed (4); executor default name changed (1, detected
  only after a fixture row for an executor without `id` was added; before that the mutation passed).

## Decisions and divergences

- Missing and `null` are treated alike where the source uses `== null`, and kept distinct where it uses `??` against a
  present value. The `??` default is applied to `null` as well, as in JavaScript.
- `resolveBudgetGate({})` returns `{}`: an empty object is truthy in JavaScript, and the port does not treat it as absent.
- Dispatch with a budget that has raw keys but no configured limit returns `budgetGate: null`, not a failure.
- Environment validation uses the POSIX environment builder (ADR-0006). The source's `platform` option is not
  represented; the fixtures were recorded with `platform: linux`. Windows environment rules are UNVERIFIED.

## Limits

- Objects are plain dicts and lists only. A Map or class instance, which the source would treat as an object, is not
  tested.
- Falsy non-null values for `executor` (for example `0` or `""`) are not in the fixtures; the port treats only `None`
  as absent.
- The message texts depend on the path-policy and environment modules; those are covered by their own fixtures.
