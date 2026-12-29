import { writeFileSync, readFileSync } from "node:fs"
import { createApprovalContext, evaluateDurableApproval, buildApprovalGrant, approvalBindingId } from "/home/user/smag/packages/smag-governance/src/approval.mjs"
function dec(v) {
  if (v === null || typeof v !== "object") return v
  if (Array.isArray(v)) return v.map(dec)
  if ("$undef" in v) return undefined
  if ("$num" in v) return { NaN: NaN, Infinity: Infinity, "-Infinity": -Infinity }[v.$num]
  return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, dec(x)]))
}
function enc(v) {
  if (v === undefined) return { $undef: true }
  if (typeof v === "number" && !Number.isFinite(v)) return { $num: String(v) }
  if (Array.isArray(v)) return v.map(enc)
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)]))
  return v
}
const cases = JSON.parse(readFileSync(process.argv[2], "utf8"))
const rows = []
for (const c of cases) {
  let outcome
  try {
    if (c.op === "context") outcome = { value: enc(createApprovalContext(dec(c.input))) }
    else if (c.op === "evaluate") outcome = { value: enc(evaluateDurableApproval(dec(c.approval), dec(c.context), c.options ? dec(c.options) : {})) }
    else if (c.op === "grant") outcome = { value: enc(buildApprovalGrant(dec(c.input))) }
    else if (c.op === "binding") outcome = { value: approvalBindingId(dec(c.context)) }
    else throw new Error("op")
  } catch (e) { outcome = { error: true } }
  rows.push({ id: c.id, op: c.op, input: c, outcome })
}
writeFileSync(process.argv[3], JSON.stringify({ generator: "approval.mjs (createApprovalContext, evaluateDurableApproval, buildApprovalGrant, approvalBindingId)", rows }, null, 1) + "\n")
console.log("rows", rows.length, "errors", rows.filter((r) => r.outcome.error).map((r) => r.id).join(","))
process.exit(0)
