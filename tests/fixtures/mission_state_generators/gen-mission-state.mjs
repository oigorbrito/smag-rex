import { readFileSync, writeFileSync, mkdirSync, rmSync, readdirSync, existsSync } from "node:fs"
import { join } from "node:path"
import * as M from "/home/user/smag/packages/smag-governance/src/mission-state.mjs"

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
const captured = (fn) => async () => {
  try { return { value: norm(enc(await fn())) } } catch (error) { return { threw: error.message } }
}

const rows = []
for (const c of cases) {
  const row = { id: c.id }
  if (c.validate !== undefined) {
    const r = await captured(() => { M.validateMission(dec(c.validate)); return "valid" })()
    row.outcome = r
  } else if (c.create) {
    const r = await captured(() => M.createMission(c.create.missionId, c.create.source, c.create.workUnits ?? [], c.create.options ?? {}))()
    row.outcome = r
  } else {
    const dir = join(scratch, c.id)
    rmSync(dir, { recursive: true, force: true })
    mkdirSync(dir, { recursive: true })
    if (c.seedFile) {
      mkdirSync(join(dir, ".smag", "missions"), { recursive: true })
      writeFileSync(join(dir, ".smag", "missions", `${c.seedFile.missionId}.json`), JSON.stringify(c.seedFile, null, 2) + "\n")
    }
    let mission = c.mission === undefined ? undefined : dec(c.mission)
    const ops = []
    for (const op of c.ops) {
      try {
        let value
        if (op.op === "status") { M.updateMissionStatus(mission); value = null }
        else if (op.op === "next") { const wu = M.getNextEligibleWorkUnit(mission); value = wu ? wu.workUnitId : null }
        else if (op.op === "select") { const wu = await M.selectAndStartNextWorkUnit(mission, dir, op.executor ?? "default-executor"); value = wu ? wu.workUnitId : null }
        else if (op.op === "record") { value = await M.recordWorkUnitResult(mission, op.id, dec(op.result), dir) }
        else if (op.op === "reconcile") { value = await M.reconcileWorkUnit(mission, op.id, op.action, dir) }
        else if (op.op === "load") { mission = await M.loadMission(op.id, dir); value = null }
        else if (op.op === "save") { await M.saveMission(mission, dir); value = null }
        ops.push({ op: op.op, ok: true, value: norm(enc(value ?? null)), mission: norm(enc(mission)) })
      } catch (error) {
        ops.push({ op: op.op, threw: error.message, mission: norm(enc(mission)) })
      }
    }
    const missionsDir = join(dir, ".smag", "missions")
    const files = existsSync(missionsDir) ? readdirSync(missionsDir).sort() : []
    row.ops = ops
    row.files = files
    row.fileContent = files.length === 1 && c.mission ? norm(JSON.parse(readFileSync(join(missionsDir, files[0]), "utf8"))) : null
  }
  rows.push({ ...row, scenario: c })
}
writeFileSync(outPath, JSON.stringify({ generator: "mission-state.mjs (pure rules, atomic save/load, transitions)", rows }, null, 1) + "\n")
console.log("rows", rows.length)
