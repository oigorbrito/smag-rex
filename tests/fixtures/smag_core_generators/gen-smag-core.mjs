// Generates smag_core_parity.json from the donor's smag-core.mjs and executor-discovery.mjs.
// Factories are injected and only record their arguments: no process is started.
// Usage: node gen-smag-core.mjs cases-smag-core.json ../smag_core_parity.json
import { readFileSync, writeFileSync } from "node:fs"
import * as core from "/home/user/smag/packages/smag-governance/src/smag-core.mjs"
import { resolveExecutor, selectExecutor } from "/home/user/smag/packages/smag-governance/src/executor-discovery.mjs"

const [, , casesPath, outPath] = process.argv
const cases = JSON.parse(readFileSync(casesPath, "utf8"))

function enc(v) {
  if (v === undefined) return { $undef: true }
  if (Array.isArray(v)) return v.map(enc)
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)]))
  return v
}
// Functions cannot be recorded as data; the port records them as absent too (see the Python test).
const plain = (args) => JSON.parse(JSON.stringify(args))
const attempt = (fn) => { try { return { value: enc(fn()) } } catch (error) { return { threw: error.message } } }

const rows = []
for (const e of cases.exit) rows.push({ kind: "exit", input: e, ...attempt(() => core.exitCodeFor(e)) })
for (const c of cases.resolve) {
  rows.push({ kind: "resolve", name: c.name, input: c, ...attempt(() => resolveExecutor(c.id, cases.discovered)) })
}
for (const c of cases.select) {
  rows.push({ kind: "select", name: c.name, input: c, ...attempt(() => selectExecutor(c.preferred, cases.discovered)) })
}
for (const c of cases.selection) {
  rows.push({
    kind: "selection", name: c.name, input: c,
    ...attempt(() => core.resolveOperationalExecutorSelection({
      explicitExecutor: c.explicitExecutor, routingMetadata: c.routingMetadata, discovered: cases.discovered,
    })),
  })
}

for (const c of cases.builder) {
  const saved = {}
  for (const [k, v] of Object.entries(c.env ?? {})) { saved[k] = process.env[k]; process.env[k] = v }
  for (const k of ["SMAG_MINI_SWE_MODEL", "SMAG_SWE_AGENT_MODEL"]) if (!(k in (c.env ?? {}))) { saved[k] = process.env[k]; delete process.env[k] }
  const calls = []
  const deps = {
    createMiniSweAdapter: (args) => { calls.push({ factory: "mini", args: plain(args) }); return { kind: "mini" } },
    createSweAgentAdapter: async (args) => {
      calls.push({ factory: "swe", args: plain({ ...args, createBridge: undefined }) })
      await args.createBridge()
      return { kind: "swe" }
    },
    createSweAgentBridge: (opts) => { calls.push({ factory: "bridge", args: plain(opts) }); return { kind: "bridge" } },
    createProcessAdapter: (args) => { calls.push({ factory: "process", args: plain({ ...args, run: undefined }) }); return { kind: "process" } },
  }
  let result
  try {
    result = core.buildOperationalExecutorAdapter(c.executor, c.runtime, c.config, deps)
    if (result && typeof result.then === "function") result = await result
    rows.push({ kind: "builder", name: c.name, input: c, value: enc(result), calls: enc(calls) })
  } catch (error) {
    rows.push({ kind: "builder", name: c.name, input: c, threw: error.message, calls: enc(calls) })
  }
  for (const [k, v] of Object.entries(saved)) { if (v === undefined) delete process.env[k]; else process.env[k] = v }
}
writeFileSync(outPath, JSON.stringify(rows, null, 2) + "\n")
console.log(`wrote ${rows.length} rows to ${outPath}`)
