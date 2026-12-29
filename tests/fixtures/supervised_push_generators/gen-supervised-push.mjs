// Generates supervised_push_parity.json from the donor's supervisedPush and recordCIStatus.
// Usage: node gen-supervised-push.mjs cases-supervised-push.json ../supervised_push_parity.json
import { readFileSync, writeFileSync } from "node:fs"
import { supervisedPush, recordCIStatus } from "/home/user/smag/packages/smag-governance/src/supervised-push.mjs"

const [, , casesPath, outPath] = process.argv
const cases = JSON.parse(readFileSync(casesPath, "utf8"))

function enc(v) {
  if (v === undefined) return { $undef: true }
  if (Array.isArray(v)) return v.map(enc)
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)]))
  return v
}

const rows = []
for (const c of cases.push) {
  // The script maps each git subcommand to its scripted result; an unscripted command fails loudly.
  const runProcess = async ({ args }) => {
    const r = c.script[args[0]]
    if (!r) throw new Error(`unscripted git ${args[0]}`)
    return r
  }
  const value = await supervisedPush({ ...c.opts, runProcess })
  rows.push({ kind: "push", name: c.name, input: c, value: enc(value) })
}
for (const c of cases.ci) {
  const fetchChecks = async () => {
    if (c.fetchError) throw new Error(c.fetchError)
    return c.checks
  }
  const value = await recordCIStatus({ sha: c.sha, fetchChecks })
  rows.push({ kind: "ci", name: c.name, input: c, value: enc(value) })
}
writeFileSync(outPath, JSON.stringify(rows, null, 2) + "\n")
console.log(`wrote ${rows.length} rows to ${outPath}`)
