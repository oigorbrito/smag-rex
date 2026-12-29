import { writeFileSync, readFileSync } from "node:fs"
import { prepareIsolationExecution, createNativeIsolationProvider, evaluateIsolationRequirement } from "/home/user/smag/packages/smag-governance/src/isolation.mjs"
function dec(v) { if (v === null || typeof v !== "object") return v; if (Array.isArray(v)) return v.map(dec); if ("$undef" in v) return undefined; return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, dec(x)])) }
function enc(v) { if (v === undefined) return { $undef: true }; if (Array.isArray(v)) return v.map(enc); if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)])); return v }
function buildProvider(spec) {
  if (spec === undefined) return undefined
  if (spec === null) return null
  if (spec === "native") return createNativeIsolationProvider()
  const p = { id: spec.id }
  if (spec.prepare) {
    const pr = spec.prepare
    if (pr.throw !== undefined) p.prepare = async () => { throw new Error(pr.throw) }
    else if (pr.throwValue !== undefined) p.prepare = async () => { throw pr.throwValue }
    else p.prepare = async () => dec(pr.return)
  }
  return p
}
const cases = JSON.parse(readFileSync(process.argv[2], "utf8"))
const rows = []
for (const c of cases) {
  const runtime = dec(c.runtime ?? { command: "noop", args: [] })
  let outcome
  try {
    if (c.op === "evaluate") {
      const provider = buildProvider(c.provider)
      const args = [dec(c.requirement), ...(provider === undefined ? [] : [provider]), runtime]
      const result = provider === undefined ? await prepareIsolationExecution(args[0], undefined, runtime) : await prepareIsolationExecution(args[0], provider, runtime)
      outcome = { value: enc(result) }
    } else if (c.op === "decisionOnly") {
      outcome = { value: enc(await evaluateIsolationRequirement(dec(c.requirement), c.provider === undefined ? undefined : buildProvider(c.provider))) }
    }
  } catch (e) { outcome = { threw: e.message } }
  rows.push({ id: c.id, input: c, outcome })
}
writeFileSync(process.argv[3], JSON.stringify({ generator: "isolation.mjs prepareIsolationExecution, evaluateIsolationRequirement", rows }, null, 1) + "\n")
console.log("rows", rows.length)
process.exit(0)
