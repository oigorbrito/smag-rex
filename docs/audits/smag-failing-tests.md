# Audit: the two failing tests in `old-smag` (`packages/smag-governance`)

Status: investigated. Source repository not modified. Gate: ADR-0001 G2 requires these to be investigated.

## Reproduction

```bash
cd packages/smag-governance
/opt/node24/bin/node --test test/*.test.mjs                     # tokens present in container: 774 pass, 1 fail
env -u GITHUB_TOKEN -u GH_TOKEN /opt/node24/bin/node --test test/*.test.mjs   # 775 pass, 0 fail
node --test test/*.test.mjs                                     # Node 22.24.0: 774 pass, 1 fail (doctor)
```

## Finding 1: `doctor passes Node.js and git checks in current environment`

- Classification: **environment**. Not a source defect.
- Cause: `src/doctor.mjs` requires Node.js >= 24 (`package.json` engines `>=24`). The default `node` in this container is 22.24.0, so the check correctly reports `FAIL (requires >= 24)`. The test hard-codes a PASS expectation, so it assumes the runtime matches the engine declaration.
- Evidence: passes on Node 24.24.0 (`/opt/node24/bin/node`); fails on Node 22.24.0.
- Fix options: run the suite on Node 24 (the declared runtime); or make the test derive its expectation from `process.version` (a test change, not a product change).

## Finding 2: `GitHub App credentials exchange JWT and POSTs to access_tokens endpoint`

- Classification: **environment and test isolation**. Not a source defect in the operator logic.
- Cause: `src/github-operator.mjs` resolves `token = opts.token ?? process.env.GITHUB_TOKEN`. When `GITHUB_TOKEN` is set, `getActiveToken()` returns it immediately and never performs the App JWT exchange. The test passes App credentials but no token, so the environment token silently takes precedence. The request then goes to `GET /repos/owner/repo/issues` with the environment token, and GitHub answers 401 "Bad credentials".
- The test is also not hermetic: `githubPost` hard-codes `hostname: "api.github.com"`, so the test performs a real HTTPS call. Its outcome depends on network access and on GitHub's answer. In this container `api.github.com` answers 403 through the proxy.
- Evidence: passes with `GITHUB_TOKEN` and `GH_TOKEN` unset (775/775 on Node 24); fails with them set (774/775).

## Design observation (not a failure)

Explicit App credentials passed to `createGitHubOperator` lose to an ambient `GITHUB_TOKEN`. That precedence is silent. Making explicit `appId`/`privateKey` options win over the environment is a behavior decision for the owner, not something the test investigation can settle. Recorded here, not changed.

## Recommended handling in smag-rex

- Port the GitHub operator only with an injectable transport, so its token-exchange tests can run without network (this also resolves finding 2's isolation problem).
- Make the doctor expectation depend on the declared runtime, or run the gate on Node 24 only.
- Decide the precedence between explicit App credentials and an ambient token before porting the operator.

## Limits

- Observed on one container (Linux, Node 22.24.0 default, Node 24.24.0 at `/opt/node24`, git 2.43.0). Not checked on Windows or macOS.
- `api.github.com` was not reachable with a valid credential, so the successful token-exchange path was not exercised against real GitHub.
