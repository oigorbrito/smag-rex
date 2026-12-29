// Generates swe_agent_adapter_parity.json by driving the donor's createSweAgentRuntimeAdapter with a scripted bridge.
// Usage: node gen-swe-agent-adapter.mjs cases.json ../swe_agent_adapter_parity.json <work-dir>
import { readFileSync, writeFileSync, mkdirSync, rmSync } from "node:fs"
import path from "node:path"
import { createSweAgentRuntimeAdapter } from "/home/user/smag/packages/smag-governance/src/swe-agent-runtime-adapter.mjs"

const [, , casesPath, outPath, workRoot] = process.argv
const cases = JSON.parse(readFileSync(casesPath, "utf8"))

function enc(v) {
  if (v === undefined) return { $undef: true }
  if (Array.isArray(v)) return v.map(enc)
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)]))
  return v
}

const rows = []
for (const c of cases) {
  const dir = path.join(workRoot, c.name)
  rmSync(dir, { recursive: true, force: true })
  mkdirSync(dir, { recursive: true })
  for (const [rel, content] of Object.entries(c.files)) {
    mkdirSync(path.dirname(path.join(dir, rel)), { recursive: true })
    writeFileSync(path.join(dir, rel), content)
  }
  const bridgeInputs = []
  const adapter = createSweAgentRuntimeAdapter({
    createBridge: async () => ({
      execute: async (input) => {
        bridgeInputs.push({ task: input.task, files: input.workspaceSnapshot?.files ?? null })
        return c.outcome
      },
    }),
  })
  const input = { task: "fix the bug", harness: c.harness, policy: c.policy ?? { allow: ["src/**"] } }
  if (!c.noCwd) input.cwd = dir
  let value, threw
  try {
    await adapter.prepare({})
    await adapter.build({})
    value = await adapter.execute(input)
  } catch (error) {
    threw = error.message
  }
  const files = {}
  for (const rel of c.checkFiles) files[rel] = readFileSync(path.join(dir, rel), "utf8")
  rows.push({ name: c.name, input: c, bridgeInputs: enc(bridgeInputs), value: enc(value), threw, files })
  rmSync(dir, { recursive: true, force: true })
}
writeFileSync(outPath, JSON.stringify(rows, null, 2) + "\n")
console.log(`wrote ${rows.length} rows to ${outPath}`)
