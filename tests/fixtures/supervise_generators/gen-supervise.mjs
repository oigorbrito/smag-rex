import { writeFileSync, readFileSync, mkdirSync, rmSync, writeFileSync as wf, readdirSync, statSync, existsSync } from "node:fs"
import { join, dirname, relative } from "node:path"
import { execFileSync } from "node:child_process"
import { supervise } from "/home/user/smag/packages/smag-governance/src/supervise.mjs"

const [, , casesPath, outPath, scratch] = process.argv
const cases = JSON.parse(readFileSync(casesPath, "utf8"))

function dec(v) {
  if (v === null || typeof v !== "object") return v
  if (Array.isArray(v)) return v.map(dec)
  if ("$undef" in v) return undefined
  return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, dec(x)]))
}
function enc(v) {
  if (v === undefined) return { $undef: true }
  if (typeof v === "number" && (Number.isNaN(v) || !Number.isFinite(v) || Object.is(v, -0))) return { $num: Object.is(v, -0) ? "-0" : String(v) }
  if (Array.isArray(v)) return v.map(enc)
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)]))
  return v
}
function materialize(dir, tree) {
  mkdirSync(dir, { recursive: true })
  for (const entry of tree ?? []) {
    const full = join(dir, entry.path)
    mkdirSync(dirname(full), { recursive: true })
    wf(full, entry.content ?? "")
  }
}
function listFiles(dir) {
  const out = []
  const walk = (current) => {
    for (const name of readdirSync(current).sort()) {
      if (name === ".git") continue
      const full = join(current, name)
      if (statSync(full).isDirectory()) walk(full)
      else out.push([relative(dir, full).replaceAll("\\", "/"), readFileSync(full, "utf8")])
    }
  }
  if (existsSync(dir)) walk(dir)
  return out
}
const GIT = ["-c", "user.name=smag", "-c", "user.email=smag@localhost"]
function initGit(dir) {
  execFileSync("git", ["init", "-q"], { cwd: dir })
  execFileSync("git", [...GIT, "add", "-A"], { cwd: dir })
  execFileSync("git", [...GIT, "commit", "-q", "-m", "base", "--allow-empty"], { cwd: dir })
}
const EXCLUDED = ["timings", "provenance", "stagingWorkspace", "targetWorkspace", "baselineIdentity"]
const EXCLUDED_EVIDENCE = ["provenance", "reproductionManifest", "totalDurationMs"]
function project(result) {
  const value = enc(result)
  for (const key of EXCLUDED) delete value[key]
  if (value.evidencePackage && typeof value.evidencePackage === "object") {
    for (const key of EXCLUDED_EVIDENCE) delete value.evidencePackage[key]
  }
  return value
}

const rows = []
for (const scenario of cases) {
  const base = join(scratch, scenario.id)
  rmSync(base, { recursive: true, force: true })
  const targetDir = join(base, "target")
  const stagingDir = join(base, "staging")
  materialize(targetDir, scenario.target?.tree)
  mkdirSync(stagingDir, { recursive: true })
  if (scenario.target?.git) initGit(targetDir)

  const hookCalls = []
  const runnerCalls = []
  const executorStartCalls = []
  const runner = async (opts) => {
    const cwdKind = opts.cwd === stagingDir ? "staging" : opts.cwd === targetDir ? "target" : "other"
    runnerCalls.push({ command: opts.command ?? null, cwdKind })
    return scenario.options?.commands?.[opts.command] ?? { ok: true, kind: "exit", code: 0, stdout: "", stderr: "" }
  }
  const executorSpec = scenario.options?.executor
  const executorAdapter = executorSpec === undefined ? undefined : {
    async execute(params) {
      runnerCalls.push({ adapter: true, cwdKind: params.cwd === stagingDir ? "staging" : "other" })
      if (executorSpec.throw) throw new Error(executorSpec.throw)
      for (const w of executorSpec.writes ?? []) {
        const full = join(params.cwd, w.path)
        mkdirSync(dirname(full), { recursive: true })
        wf(full, w.content)
      }
      return executorSpec.result ?? { ok: true, status: "PASS", kind: "exit", code: 0, stdout: "", stderr: "" }
    },
  }
  const hookFor = (name) => {
    const spec = scenario.hooks?.[name]
    if (!spec) return undefined
    return async () => {
      hookCalls.push(name)
      if (spec.throw) throw new Error(spec.throw)
      if (spec.gitCommit) execFileSync("git", [...GIT, "commit", "-q", "--allow-empty", "-m", spec.gitCommit], { cwd: targetDir })
      if (spec.writeTarget) {
        const full = join(targetDir, spec.writeTarget.path)
        mkdirSync(dirname(full), { recursive: true })
        wf(full, spec.writeTarget.content)
      }
    }
  }
  const hooks = scenario.hooks ? {
    beforeStagingAcceptance: hookFor("beforeStagingAcceptance"),
    beforePromotion: hookFor("beforePromotion"),
  } : undefined

  const input = { ...dec(scenario.input) }
  if (!("targetWorkspace" in scenario.input)) input.targetWorkspace = targetDir
  if (!("stagingRoot" in scenario.input)) input.stagingRoot = stagingDir
  if (hooks) input.hooks = hooks
  const options = {
    runProcess: runner,
    executorAdapter,
    approvalNow: 1700000000000,
    onExecutorStart: scenario.options?.recordExecutorStart ? (args) => executorStartCalls.push({ command: args.command, args: args.args, cwdKind: args.cwd === stagingDir ? "staging" : "other" }) : undefined,
  }

  let outcome
  try {
    const result = await supervise(input, options)
    outcome = { value: project(result) }
  } catch (error) {
    outcome = { threw: error.message }
  }
  rows.push({
    id: scenario.id,
    input: scenario,
    outcome,
    hookCalls,
    runnerCalls,
    executorStartCalls,
    targetAfter: listFiles(targetDir),
  })
}
writeFileSync(outPath, JSON.stringify({ generator: "supervise.mjs supervise (injected runner, adapter and hooks)", excluded: { top: EXCLUDED, evidence: EXCLUDED_EVIDENCE }, rows }, null, 1) + "\n")
console.log("rows", rows.length)
process.exit(0)
