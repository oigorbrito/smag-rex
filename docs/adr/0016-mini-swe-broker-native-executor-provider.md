# ADR-0016: Port the mini-SWE command broker, the native executor and the Responses provider

Status: accepted. The native executor is ported as a CLI (process), tested end to end against a scripted local API.
Not verified: a live OpenAI endpoint, a real mini-SWE run (G2, UNKNOWN_EXTERNAL).

## Scope

- `src/smag_rex/mini_swe_command_broker.py` — ports `mini-swe-command-broker.mjs`: the allowlisted broker, the isolated
  broker with an isolation attestation, the `smag-*` virtual commands, and the command-line parser.
- `src/smag_rex/native_executor.py` — ports the tool loop of `native-executor.mjs` and its CLI (`run`, `--version`, exit
  codes 0, 1, 2). The tool contract (names, schemas, instructions) is loaded from
  `src/smag_rex/data/native_executor_contract.json`, extracted from the source so the model sees the same text.
- `src/smag_rex/provider_layer.py` — ports `provider-layer.mjs`: the Responses POST, the cloud/local key rules, the
  source's error messages, and usage/cost normalisation.

## Evidence

| Check | Cases | Result |
|---|---|---|
| Command parser (`parse:` rows) | 14 | pass |
| Broker over the capability boundary (fresh workspace per case; tree after each call compared) | 45 | pass |
| Isolated broker (attestation and runner calls) | 8 | pass |
| Native executor, Node CLI vs Python CLI, scripted HTTP server, requests compared byte for byte | 20 | pass |
| Provider usage and cost normalisation table | 11 + 8 | pass |

Mutations in scratch copies, each detected: broker shell-syntax check removed (6 failures); host-escape check removed
(5); JavaScript `parseInt` replaced by a strict integer check (1); isolated network capability requirement removed (1);
native depth default removed (3); `previous_response_id` chaining removed (many); JSON output separators changed
(many); cloud Bearer header removed (1).

## Fidelity decisions

- JavaScript whitespace (`\s`, `trim`) is an explicit set: it includes NBSP and BOM and excludes U+001C..U+001F, which
  Python's `str` methods get wrong. A recorded case covers each.
- `parseInt` reads a leading integer (`"1abc"` is 1). Reproduced and recorded.
- The base64 payload check is a full-string match (`$` without multiline). Python's `$` would accept a trailing newline.
- Absent keys (JavaScript `undefined`) and `null` are distinguished in usage normalisation (`??` and `Number`).

## Limits, stated plainly

- The source's local helpers in `native-executor.mjs` (`listFiles`, `walk`, `readFile`, `writeFile`, `replaceText`,
  `runCommand`, `resolveWorkspacePath`) are dead code: no tool call reaches them. Not ported.
- `run_command` in the native executor runs any program without a shell (no allowlist), with the environment filtered
  of API keys. This is the source's design and a wider surface than the mini-SWE broker. Recorded; the boundary, not a
  command list, is its control.
- UTF-8 decoding of base64 payloads uses replacement characters; Node's replacement count can differ on invalid bytes.
  Fixtures use valid UTF-8 only.
- Argument JSON parse errors carry each engine's message; tests check the failure, not the text.
- `Number()` on hexadecimal, octal and binary string literals is not reproduced (provider usage fields only).
- Stderr text from `cat` (`No such file or directory`) comes from the system and is shared by both runs in one container.

## Process note

One scenario first used a 1 ms command timeout. Whether `echo` finished in 1 ms was a race: the recording passed and the
port timed out. The scenario was changed to a deterministic one (`sleep 3` must time out). Rule kept: no fixture case
may depend on a time shorter than the process start.
