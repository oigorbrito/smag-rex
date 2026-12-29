import { writeFileSync, readFileSync, mkdirSync, rmSync, writeFileSync as wf, symlinkSync } from "node:fs"
import { join, dirname } from "node:path"
import { buildExecutorHarness, createHarnessTrajectoryGuard } from "/home/user/smag/packages/smag-governance/src/executor-harness.mjs"

const SCRATCH = process.argv[4]
function enc(v) {
  if (v === undefined) return { $undef: true }
  if (typeof v === "number" && (Number.isNaN(v) || !Number.isFinite(v) || Object.is(v, -0))) return { $num: Object.is(v, -0) ? "-0" : String(v) }
  if (Array.isArray(v)) return v.map(enc)
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)]))
  return v
}
function dec(v) {
  if (v === null || typeof v !== "object") return v
  if (Array.isArray(v)) return v.map(dec)
  if ("$undef" in v) return undefined
  return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, dec(x)]))
}
function materialize(dir, spec) {
  rmSync(dir, { recursive: true, force: true })
  mkdirSync(dir, { recursive: true })
  for (const entry of spec) {
    const full = join(dir, entry.path)
    mkdirSync(dirname(full), { recursive: true })
    if (entry.symlink !== undefined) { symlinkSync(entry.symlink, full); continue }
    if (entry.hex !== undefined) { wf(full, Buffer.from(entry.hex, "hex")); continue }
    if (entry.fill) { wf(full, entry.fill.char.repeat(entry.fill.count)); continue }
    wf(full, entry.content ?? "")
  }
}
const spec = JSON.parse(readFileSync(process.argv[2], "utf8"))
const rows = []
for (const scenario of spec.harness) {
  const dir = join(SCRATCH, scenario.id)
  materialize(dir, scenario.tree)
  // Default policy: allow everything, unless the scenario gives a policy or is a no-policy scenario.
  // A scenario that supplies workspaceRoot keeps it (used for the invalid-root rows).
  const base = scenario.input === null ? null : dec(scenario.input)
  let input
  if (base === null) input = null
  else {
    input = { ...base }
    if (!("policy" in scenario.input) && !scenario.id.startsWith("no-policy")) input.policy = { allow: ["**"] }
    if (!("workspaceRoot" in scenario.input)) input.workspaceRoot = dir
  }
  let outcome
  try { outcome = { value: enc(await buildExecutorHarness(input)) } } catch (e) { outcome = { threw: e.message } }
  rows.push({ id: scenario.id, kind: "harness", input: scenario, outcome })
}
for (const seq of spec.guard) {
  const guard = seq.options === undefined ? createHarnessTrajectoryGuard() : (seq.options === null ? null : createHarnessTrajectoryGuard(dec(seq.options)))
  const steps = []
  for (const step of seq.steps) {
    const action = step.action === undefined ? undefined : dec(step.action)
    try {
      if (step.op === "before") steps.push({ value: guard.beforeAction(action) })
      else { guard.afterAction(action, dec(step.result)); steps.push({ value: null }) }
    } catch (e) { steps.push({ threw: e.message }) }
  }
  rows.push({ id: seq.id, kind: "guard", input: seq, outcome: { steps, snapshot: guard.snapshot() } })
}
// Collation: printable ASCII order and a deterministic pair sample, both measured with localeCompare.
const chars = []
for (let c = 0x20; c <= 0x7e; c++) chars.push(String.fromCharCode(c))
const sorted = [...chars].sort((a, b) => a.localeCompare(b)).join("")
const alpha = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-$/ "
let seed = 20260829
const rnd = (n) => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed % n }
const gen = () => { const len = 1 + rnd(10); let s = ""; for (let i = 0; i < len; i++) s += alpha[rnd(alpha.length)]; return s }
const pairs = []
for (let i = 0; i < 3000; i++) { const a = gen(), b = gen(); pairs.push([a, b, Math.sign(a.localeCompare(b))]) }
writeFileSync(process.argv[3], JSON.stringify({ generator: "executor-harness.mjs buildExecutorHarness, createHarnessTrajectoryGuard; localeCompare for collation", rows, collation: { printableAsciiSorted: sorted, pairs } }, null, 1) + "\n")
console.log("rows", rows.length, "pairs", pairs.length)
process.exit(0)
