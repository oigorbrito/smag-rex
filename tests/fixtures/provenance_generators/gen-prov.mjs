import { writeFileSync, readFileSync } from "node:fs"
import { hashStructured, sanitizeAcceptance, sanitizeRuntimePolicy } from "/home/user/smag/packages/smag-governance/src/provenance.mjs"

// Decode the fixture encoding into JS values.
function dec(v) {
  if (v === null || typeof v !== "object") return v
  if (Array.isArray(v)) return v.map(dec)
  if ("$undef" in v) return undefined
  if ("$num" in v) return { NaN: NaN, Infinity: Infinity, "-Infinity": -Infinity, "-0": -0 }[v.$num]
  return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, dec(x)]))
}
// Encode JS results so undefined/NaN survive JSON.
function enc(v) {
  if (v === undefined) return { $undef: true }
  if (typeof v === "number" && !Number.isFinite(v)) return { $num: String(v) }
  if (Array.isArray(v)) return v.map(enc)
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)]))
  return v
}

const cases = JSON.parse(readFileSync(process.argv[2], "utf8"))
const rows = []
for (const c of cases.hash) {
  const input = dec(c.input)
  let out
  try { out = { hash: hashStructured(input) } } catch (e) { out = { throws: true } }
  rows.push({ id: c.id, fn: "hashStructured", input: c.input, outcome: out })
}
for (const c of cases.acceptance) {
  rows.push({ id: c.id, fn: "sanitizeAcceptance", input: c.input, outcome: { value: enc(sanitizeAcceptance(dec(c.input))) } })
}
for (const c of cases.runtime) {
  rows.push({ id: c.id, fn: "sanitizeRuntimePolicy", input: c.input, outcome: { value: enc(sanitizeRuntimePolicy(dec(c.input))) } })
}
writeFileSync(process.argv[3], JSON.stringify({ generator: "provenance.mjs hashStructured, sanitizeAcceptance, sanitizeRuntimePolicy", rows }, null, 1) + "\n")
console.log("rows", rows.length)
process.exit(0)
