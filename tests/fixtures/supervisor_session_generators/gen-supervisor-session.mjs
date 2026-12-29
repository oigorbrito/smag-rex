import { readFileSync, writeFileSync } from "node:fs"
import { createSupervisorSession } from "/home/user/smag/packages/smag-governance/src/supervisor-session.mjs"

const [, , casesPath, outPath] = process.argv
const cases = JSON.parse(readFileSync(casesPath, "utf8"))

function stripAt(value) {
  if (Array.isArray(value)) return value.map(stripAt)
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).filter(([k]) => k !== "at").map(([k, v]) => [k, stripAt(v)]))
  }
  return value
}
function enc(v) {
  if (v === undefined) return { $undef: true }
  if (Array.isArray(v)) return v.map(enc)
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, enc(x)]))
  return v
}

const rows = []
for (const scenario of cases) {
  const adapterCalls = []
  const superviseCalls = []
  const upstreamCalls = []
  const onEventCalls = []
  const spec = scenario.supervise ?? {}
  const adapterSpec = scenario.adapter
  const adapterFor = (name, value) => {
    if (value === undefined) return undefined
    return async (payload) => {
      adapterCalls.push(name)
      if (value === "ok") return undefined
      if (value.throw) throw new Error(value.throw)
      return value
    }
  }
  const executorAdapter = adapterSpec ? {
    prepare: adapterFor("prepare", adapterSpec.prepare ?? "ok"),
    build: adapterFor("build", adapterSpec.build ?? "ok"),
    readiness: async (payload) => {
      adapterCalls.push("readiness")
      const v = adapterSpec.readiness ?? { status: "READY" }
      if (v.throw) throw new Error(v.throw)
      return v
    },
  } : undefined

  const supervise = async (input, options) => {
    superviseCalls.push({ targetWorkspace: input.targetWorkspace, optionKeys: Object.keys(options).sort(), hasAdapter: options.executorAdapter != null })
    for (const ev of spec.startEvents ?? []) {
      await options.onExecutorStart({ command: ev.command })
    }
    for (const ev of spec.processEvents ?? []) options.onProcessEvent(ev)
    if (spec.throw) throw new Error(spec.throw)
    return spec.result ?? { finalDecision: "PASS", reason: "scripted", runtime: { status: "PASS" } }
  }

  const options = {
    supervise,
    executorAdapter,
    onEvent: (event) => {
      onEventCalls.push(event)
      if (scenario.onEventThrows) throw new Error("observer failed")
    },
  }
  if (scenario.readinessProbe) {
    const p = scenario.readinessProbe
    options.readinessProbe = async () => {
      if (p.throw) throw new Error(p.throw)
      return p.value
    }
  }

  const session = createSupervisorSession(scenario.input, options)
  const actions = []
  for (const action of scenario.actions) {
    try {
      if (action === "build") {
        const r = await session.build()
        actions.push({ action, ok: true, value: r === session ? "session" : "other", state: session.state })
      } else if (action === "run" || action === "runUpstream") {
        const ru = scenario.runUpstream ?? {}
        const runOptions = action === "runUpstream" ? {
          onExecutorStart: (info) => {
            upstreamCalls.push({ kind: "start", info })
            if (ru.startThrows) throw new Error(ru.startThrows)
          },
          onProcessEvent: (ev) => {
            upstreamCalls.push({ kind: "process", ev })
            if (ru.processThrows) throw new Error("upstream process observer failed")
          },
        } : {}
        const r = await session.run(runOptions)
        actions.push({ action, ok: true, value: stripAt(enc(r)), state: session.state })
      } else if (action === "snapshot") {
        actions.push({ action, ok: true, value: stripAt(enc(session.snapshot())), state: session.state })
      }
    } catch (error) {
      actions.push({ action, threw: error.message, name: error.name, state: session.state })
    }
  }

  rows.push({
    id: scenario.id,
    scenario,
    actions,
    finalState: session.state,
    snapshot: stripAt(enc(session.snapshot())),
    onEventCalls: stripAt(enc(onEventCalls)),
    adapterCalls,
    superviseCalls,
    upstreamCalls: stripAt(enc(upstreamCalls)),
  })
}
writeFileSync(outPath, JSON.stringify({ generator: "supervisor-session.mjs createSupervisorSession (scripted supervise, adapter, probe and observers)", rows }, null, 1) + "\n")
console.log("rows", rows.length)
