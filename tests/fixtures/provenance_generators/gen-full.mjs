import { writeFileSync } from "node:fs"
import { createExecutionProvenance } from "/home/user/smag/packages/smag-governance/src/provenance.mjs"
const inputs = [
  { id: "p-empty", input: {} },
  { id: "p-configured", input: {
      policy: { allow: ["src/**"], deny: [".env"] },
      acceptance: { staging: { command: "/usr/bin/pytest", args: ["-q", "tests/a b.py"], timeoutMs: 60000, env: { CI: "1" } }, target: { command: "npm" } },
      runtime: { command: "/opt/tools/Codex.exe", executorName: "codex-native", executorVersion: "0.9.1", provider: "openai", model: "gpt-x", envMode: "inherit", env: { A: "1" }, timeoutMs: 120000, embeddedMode: "stdio", allowedCommands: ["b", "a"], expectedExecutorVersion: "0.9.1", providerEnvironmentKeys: ["K2", "K1"], modelConfig: { t: 0.1 }, donorEnvironmentFingerprintSha256: "A".repeat(64) },
      provenance: { npmVersion: "10.0.0", gitVersion: "git version 9.9", harnessCommit: "f".repeat(40) },
    } },
  { id: "p-bad-donor-and-blank-envmode", input: { runtime: { command: "x", envMode: "   ", donorEnvironmentFingerprintSha256: "zz" } } },
]
const out = []
for (const c of inputs) {
  const prov = await createExecutionProvenance(c.input)
  out.push({ id: c.id, input: c.input, outcome: { value: prov } })
}
writeFileSync(process.argv[2], JSON.stringify({ generator: "provenance.mjs createExecutionProvenance (real probes on the recording host)", rows: out }, null, 1) + "\n")
console.log(out.map((o) => o.id + " " + o.outcome.value.environment.profile + " " + o.outcome.value.harness.commit.slice(0, 12)).join("\n"))
process.exit(0)
