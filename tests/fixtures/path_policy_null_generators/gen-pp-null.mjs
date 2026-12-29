import { writeFileSync } from "node:fs"
import { compilePathPolicy, evaluatePathPolicy, isIgnoredPath } from "/home/user/smag/packages/smag-governance/src/path-policy.mjs"
const cases = [
  { id: "null-policy", policy: null },
  { id: "null-allow", policy: { allow: null } },
  { id: "undefined-allow", policy: {} },
  { id: "null-deny-and-ignore", policy: { deny: null, ignore: null, allow: ["src/"] } },
  { id: "list-policy", policy: ["src/"] },
  { id: "allow-not-array", policy: { allow: "src/" } },
  { id: "allow-empty-string-pattern", policy: { allow: [""] } },
]
const rows = []
for (const c of cases) {
  const row = { id: c.id, input: c.policy }
  try {
    const compiled = compilePathPolicy(c.policy)
    row.compiled = { allow: compiled.allow.map((p) => p.raw), deny: compiled.deny.map((p) => p.raw), overrides: compiled.overrides.map((p) => p.raw), ignore: compiled.ignore.map((p) => p.raw) }
    row.evaluate = evaluatePathPolicy("src/a.ts", c.policy).allowed
    row.ignored = isIgnoredPath("src/a.ts", c.policy)
  } catch (e) {
    row.threw = e.message
  }
  rows.push(row)
}
writeFileSync(process.argv[2], JSON.stringify({ generator: "path-policy.mjs compilePathPolicy/evaluatePathPolicy/isIgnoredPath on null and non-array inputs", rows }, null, 1) + "\n")
console.log("rows", rows.length)
process.exit(0)
