// Generates release_gate_parity.json from the donor's evaluateReleaseGate.
// Usage: node gen-release-gate.mjs cases-release-gate.json ../release_gate_parity.json
import { readFileSync, writeFileSync } from "node:fs"
import { evaluateReleaseGate } from "/home/user/smag/packages/smag-governance/src/release-gate.mjs"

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
    return { name: c.name, input: { controls: c.controls }, value: enc(evaluateReleaseGate(c.controls)) }
  } catch (error) {
    return { name: c.name, input: { controls: c.controls }, threw: error.message }
  }
})
writeFileSync(outPath, JSON.stringify(rows, null, 2) + "\n")
console.log(`wrote ${rows.length} rows to ${outPath}`)
