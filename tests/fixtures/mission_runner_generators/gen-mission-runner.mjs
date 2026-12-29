import { readFileSync, writeFileSync, mkdirSync, rmSync, readdirSync, existsSync } from "node:fs"
import { join } from "node:path"
import * as R from "/home/user/smag/packages/smag-governance/src/mission-runner.mjs"

const [, , casesPath, outPath, scratch] = process.argv
const cases = JSON.parse(readFileSync(casesPath, "utf8"))
const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$/

function norm(v) {
  if (typeof v === "string" && ISO.test(v)) return "<ts>"
  if (Array.isArray(v)) return v.map(norm)
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, norm(x)]))
  return v
}
function enc(v) {
  if (v === undefined) return { $undef: true }
  if (typeof v === "function") return { $fn: true }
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

const rows = []
for (const c of cases) {
  const dir = join(scratch, c.id)
  rmSync(dir, { recursive: true, force: true })
  mkdirSync(join(dir, ".smag", "missions"), { recursive: true })
  if (c.config) writeFileSync(join(dir, ".smag", "config.json"), JSON.stringify(c.config, null, 2) + "\n")
  if (c.mission && c.target === "id") {
    writeFileSync(join(dir, ".smag", "missions", `${c.mission.missionId}.json`), JSON.stringify(c.mission, null, 2) + "\n")
  }

  const calls = { supervise: [], planner: [], deliberator: [], capability: [] }
  const sup = [...(c.scripts?.supervise ?? [])]
  const reps = [...(c.scripts?.replan ?? [])]
  const options = dec(c.options ?? {})
  if (c.scripts?.supervise) {
    options.superviseFn = async (input, opts) => {
      calls.supervise.push({ input: norm(enc(input)), optionKeys: Object.keys(opts ?? {}).sort() })
      const step = sup.shift()
      if (!step) throw new Error("supervise script exhausted")
      if (step.throw) throw new Error(step.throw)
      return dec(step.result)
    }
  }
  if (c.scripts?.deliberator) {
    options.deliberatorFn = async (wu) => {
      calls.deliberator.push(wu.workUnitId)
      const d = c.scripts.deliberator.byId?.[wu.workUnitId] ?? c.scripts.deliberator.default
      return d
    }
  }
  if (c.scripts?.planner || c.scripts?.replan) {
    options.plannerFn = async (arg, opts) => {
      if (opts && opts.retryContext) {
        calls.planner.push({ path: "replan", arg: norm(enc(arg)), retryContext: norm(enc(opts.retryContext)) })
        const step = reps.shift()
        if (!step) throw new Error("replan script exhausted")
        if (step.throw) throw new Error(step.throw)
        if (step.mutate) arg.task = "changed by planner"
        return dec(step.planned)
      }
      calls.planner.push({ path: "step", arg: norm(enc(arg)) })
      const mode = c.scripts?.planner?.mode
      if (mode === "throw") throw new Error(c.scripts.planner.message)
      return { ...arg, plannedInstructions: `planned:${arg.workUnitId}`, planningProfile: "p1" }
    }
  }
  if (c.scripts?.capability) {
    options.capabilityResolverFn = async (wu) => {
      calls.capability.push(wu.workUnitId)
      if (c.scripts.capability.throw) throw new Error(c.scripts.capability.throw)
      return dec(c.scripts.capability.value)
    }
  }

  const mission = c.target === "id" ? c.mission.missionId : dec(c.mission)
  const target = c.target === "id" ? c.mission.missionId : mission
  let outcome
  try {
    const value = c.kind === "step" ? await R.runMissionStep(target, dir, options) : await R.runMissionUntilStop(target, dir, options)
    outcome = { value: norm(enc(value ?? null)) }
  } catch (error) {
    outcome = { threw: error.message }
  }
  const missionsDir = join(dir, ".smag", "missions")
  const files = readdirSync(missionsDir).sort()
  const fileContent = files.length === 1 ? norm(JSON.parse(readFileSync(join(missionsDir, files[0]), "utf8"))) : null
  rows.push({ id: c.id, outcome, calls: norm(calls), files, fileContent, scenario: c })
}
writeFileSync(outPath, JSON.stringify({ generator: "mission-runner.mjs (runMissionStep, runMissionUntilStop)", rows }, null, 1) + "\n")
console.log("rows", rows.length)
