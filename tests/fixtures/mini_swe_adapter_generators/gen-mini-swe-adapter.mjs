// Generates mini_swe_adapter_parity.json by driving the donor's createMiniSweRuntimeAdapter with a scripted bridge
// and a recording command broker. No host command runs: the broker is a fake.
// Usage: node gen-mini-swe-adapter.mjs cases.json ../mini_swe_adapter_parity.json
import { readFileSync, writeFileSync } from "node:fs"
import { createMiniSweRuntimeAdapter, createGovernedMiniSweRuntimeAdapter } from "/home/user/smag/packages/smag-governance/src/mini-swe-runtime-adapter.mjs"

const [, , casesPath, outPath] = process.argv
const cases = JSON.parse(readFileSync(casesPath, "utf8"))

function enc(v) {
  if (v === undefined) return { $undef: true }
  if (Array.isArray(v)) return v.map(enc)
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)]))
  return v
}

const rows = []
for (const c of cases) {
  const brokerCalls = []
  const stagingRoot = `/staging/${c.name}`
  const commandBroker = async (request) => {
    brokerCalls.push({ command: request.command, cwd: request.cwd, rootIsStaging: request.workspaceRoot === stagingRoot, policy: request.policy })
    const scripted = c.brokerResults?.[request.command]
    return scripted ?? { ok: true, exitCode: 0, stdout: "ok" }
  }
  const createBridge = async ({ executeAction }) => {
    if (c.bridgeMode === "null") return null
    if (c.bridgeMode === "no-execute") return {}
    return {
      execute: async (input) => {
        for (const action of c.actions) {
          await executeAction(action, { timeoutMs: 1000, signal: input.signal })
        }
        return c.outcome
      },
      cancel: () => "cancelled",
      dispose: async () => {},
    }
  }
  const adapter = createMiniSweRuntimeAdapter({ version: "0.1.0", provider: "ollama", model: "llama3", createBridge, commandBroker })
  const input = { task: "fix", harness: c.harness, policy: { allow: ["src/**"] } }
  if (!c.noCwd) input.cwd = stagingRoot
  let value, threw
  try {
    await adapter.prepare({})
    await adapter.build({})
    value = await adapter.execute(input)
    if (c.twice) value = { first: value, second: await adapter.execute(input) }
  } catch (error) {
    threw = error.message
  }
  rows.push({ name: c.name, input: c, value: enc(value), threw, brokerCalls: enc(brokerCalls) })
}
// Governed construction only: the process bridge starts at prepare(), so building the adapter runs no process.
const governedCases = [
  { name: "governed-subprocess-without-isolated-runner-refused", options: { allowedCommands: ["echo"], model: "llama3" } },
  { name: "governed-restricted-construction", options: { allowedCommands: [], model: "llama3", provider: "ollama", version: "0.1.0" } },
]
for (const g of governedCases) {
  let built, threw
  try {
    const adapter = createGovernedMiniSweRuntimeAdapter(g.options)
    built = { identity: adapter.identity, capabilities: adapter.capabilities ?? null }
  } catch (error) {
    threw = error.message
  }
  rows.push({ kind: "governed", name: g.name, input: g, value: enc(built), threw })
}
writeFileSync(outPath, JSON.stringify(rows, null, 2) + "\n")
console.log(`wrote ${rows.length} rows to ${outPath}`)
