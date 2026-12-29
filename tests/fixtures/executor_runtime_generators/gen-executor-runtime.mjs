// Generates executor_runtime_parity.json from the donor's buildExecutorRuntime (codex and opencode cases only).
// Usage: node gen-executor-runtime.mjs cases-executor-runtime.json ../executor_runtime_parity.json
import { readFileSync, writeFileSync } from "node:fs"
import { buildExecutorRuntime } from "/home/user/smag/packages/smag-governance/src/smag-core.mjs"

const [, , casesPath, outPath] = process.argv
const cases = JSON.parse(readFileSync(casesPath, "utf8"))

function enc(v) {
  if (v === undefined) return { $undef: true }
  if (Array.isArray(v)) return v.map(enc)
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)]))
  return v
}

const rows = cases.map((c) => {
  try {
    return { name: c.name, input: { executor: c.executor, task: c.task, config: c.config }, value: enc(buildExecutorRuntime(c.executor, c.task, c.config)) }
  } catch (error) {
    return { name: c.name, input: { executor: c.executor, task: c.task, config: c.config }, threw: error.message }
  }
})
writeFileSync(outPath, JSON.stringify(rows, null, 2) + "\n")
console.log(`wrote ${rows.length} rows to ${outPath}`)
