import { writeFileSync, readFileSync } from "node:fs"
import { buildEvidencePackage } from "/home/user/smag/packages/smag-governance/src/evidence-package.mjs"
import { generateReproductionManifest } from "/home/user/smag/packages/smag-governance/src/reproduction-manifest.mjs"
function dec(v) {
  if (v === null || typeof v !== "object") return v
  if (Array.isArray(v)) return v.map(dec)
  if ("$undef" in v) return undefined
  if ("$num" in v) return { NaN: NaN, Infinity: Infinity, "-Infinity": -Infinity, "-0": -0 }[v.$num]
  return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, dec(x)]))
}
function enc(v) {
  if (v === undefined) return { $undef: true }
  if (typeof v === "number" && (Number.isNaN(v) || !Number.isFinite(v) || Object.is(v, -0))) return { $num: Object.is(v, -0) ? "-0" : String(v) }
  if (Array.isArray(v)) return v.map(enc)
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)]))
  return v
}
const cases = JSON.parse(readFileSync(process.argv[2], "utf8"))
const rows = []
for (const c of cases) {
  const result = dec(c.result)
  const input = c.input === undefined ? undefined : dec(c.input)
  const row = { id: c.id, input: c }
  try { row.evidence = { value: enc(buildEvidencePackage(result, input)) } } catch (e) { row.evidence = { threw: e.constructor.name } }
  try { row.manifest = { value: enc(generateReproductionManifest(result, input)) } } catch (e) { row.manifest = { threw: e.constructor.name } }
  rows.push(row)
}
writeFileSync(process.argv[3], JSON.stringify({ generator: "evidence-package.mjs buildEvidencePackage; reproduction-manifest.mjs generateReproductionManifest", rows }, null, 1) + "\n")
console.log("rows", rows.length)
process.exit(0)
