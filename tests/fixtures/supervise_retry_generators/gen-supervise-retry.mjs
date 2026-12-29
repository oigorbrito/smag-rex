import { readFileSync, writeFileSync } from "node:fs"
import { superviseWithRetry } from "/home/user/smag/packages/smag-governance/src/supervise-retry.mjs"

const [, , casesPath, outPath] = process.argv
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
  if (typeof v === "function" || typeof v === "symbol") return { $fn: typeof v }
  if (Array.isArray(v)) return v.map(enc)
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)]))
  return v
}
function seq(values) {
  let i = 0
  return () => {
    const v = values[Math.min(i, values.length - 1)]
    i++
    return v
  }
}

const rows = []
for (const scenario of cases) {
  const seenInputs = []
  const replanCalls = []
  const superviseSpec = scenario.attempts
  let superviseCall = 0
  const superviseFn = async (input) => {
    const spec = superviseSpec[Math.min(superviseCall, superviseSpec.length - 1)]
    superviseCall++
    seenInputs.push({
      attempt: input.retryContext?.attempt,
      priorCount: input.retryContext?.priorAttempts?.length,
      plannedInstructions: input.plannedInstructions,
      planningProfile: input.planningProfile,
      runtime: input.runtime,
    })
    if (spec.throw) throw new Error(spec.throw)
    return spec
  }

  const replanSpec = scenario.replan
  let replanIndex = 0
  const replanFn = async (args) => {
    replanCalls.push({
      attempt: args.attempt,
      priorCount: args.priorAttempts.length,
      replanNumber: args.replanNumber,
      plannedInstructions: args.input.plannedInstructions,
      progressState: args.progressState,
    })
    const proposal = replanSpec.proposals[Math.min(replanIndex, replanSpec.proposals.length - 1)]
    replanIndex++
    if (proposal.throw) throw new Error(proposal.throw)
    if (proposal.mutate) {
      args.input.plannedInstructions = "mutated"
      return { changes: { plannedInstructions: "mutated" } }
    }
    return dec(proposal)
  }

  const retry = (() => {
    if (scenario.retry === "absent") return undefined
    if (typeof scenario.retry !== "object" || scenario.retry === null || Array.isArray(scenario.retry)) return scenario.retry
    const r = { ...scenario.retry }
    if (r.clock) r.clock = seq(r.clock)
    if (r.shouldRetry && typeof r.shouldRetry === "object") {
      const c = r.shouldRetry.const
      r.shouldRetry = () => c
    }
    if (r.replan === "fn") r.replan = replanFn
    if (r.noProgress && typeof r.noProgress === "object" && r.noProgress.fingerprint !== undefined) {
      const fp = r.noProgress.fingerprint
      if (typeof fp === "object" && fp !== null && fp.values) {
        const next = seq(fp.values)
        r.noProgress = { ...r.noProgress, fingerprint: () => next() }
      } else if (typeof fp === "object" && fp !== null && fp.plannedFromInput) {
        r.noProgress = {
          ...r.noProgress,
          fingerprint: (context) => {
            const rt = context.input.runtime
            const envSeen = rt && typeof rt === "object" && Object.hasOwn(rt, "env") ? "has-env" : "no-env"
            const planned = typeof context.input.plannedInstructions === "string" ? context.input.plannedInstructions : "none"
            return `${planned}|${envSeen}`
          },
        }
      }
    }
    return r
  })()

  const input = dec(scenario.input ?? {})
  const options = retry === undefined ? {} : { retry }
  let outcome
  try {
    const result = await superviseWithRetry(superviseFn, input, options)
    outcome = { value: enc(result) }
  } catch (error) {
    outcome = { threw: error.message }
  }
  rows.push({ id: scenario.id, scenario, outcome, seenInputs: enc(seenInputs), replanCalls: enc(replanCalls) })
}
writeFileSync(outPath, JSON.stringify({ generator: "supervise-retry.mjs superviseWithRetry (scripted supervise and replan)", rows }, null, 1) + "\n")
console.log("rows", rows.length)
