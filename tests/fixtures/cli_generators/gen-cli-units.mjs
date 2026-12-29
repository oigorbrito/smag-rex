// Usage: node gen-cli-units.mjs <instrumented-donor-src-dir> <cases.json> <out.json>
// The donor does not export parseArgs or the printers. This generator imports an instrumented COPY of the donor src
// (made by the caller with cp -r, plus one export line appended to smag-core.mjs). The donor itself is not modified.
import { readFileSync, writeFileSync } from "node:fs"
import { spawnSync } from "node:child_process"
import { join, dirname } from "node:path"
import { fileURLToPath, pathToFileURL } from "node:url"

const [, , srcDir, casesPath, outPath] = process.argv
const core = await import(pathToFileURL(join(srcDir, "smag-core.mjs")).href)
const cases = JSON.parse(readFileSync(casesPath, "utf8"))
const here = dirname(fileURLToPath(import.meta.url))

function capture(fn) {
  const chunks = []
  const write = process.stdout.write.bind(process.stdout)
  const writeErr = process.stderr.write.bind(process.stderr)
  process.stdout.write = (c) => { chunks.push(String(c)); return true }
  process.stderr.write = () => true
  try { fn() } finally { process.stdout.write = write; process.stderr.write = writeErr }
  return chunks.join("")
}
const plain = (v) => JSON.parse(JSON.stringify(v ?? null))
const attempt = (fn) => { try { return { value: plain(fn()) } } catch (error) { return { threw: error.message } } }

const out = {}
out.argv = cases.argv.map((argv) => ({ argv, parsed: plain(core.parseArgs(argv)) }))
out.usage = capture(() => core.printUsage())
out.lifecycle = cases.lifecycle.map((event) => ({ event, stdout: capture(() => core.printStartupLifecycleEvent(event)) }))
out.headers = cases.headers.map((h) => ({ input: h, stdout: capture(() => core.printTaskHeader({ taskDescription: h.task, executor: h.executor, targetWorkspace: h.targetWorkspace, approveBeforePromote: h.approveBeforePromote })) }))
out.results = cases.results.map((r) => ({ input: r, stdout: capture(() => core.printResult(r.result, r.attempts)) }))

out.runtimes = cases.runtimes.map((c) => {
  const saved = {}
  for (const [k, v] of Object.entries(c.env)) { saved[k] = process.env[k]; process.env[k] = v }
  for (const k of ["SMAG_MINI_SWE_MODEL", "SMAG_MINI_SWE_EXPECTED_VERSION", "SMAG_SWE_AGENT_MODEL", "SMAG_SWE_AGENT_EXPECTED_VERSION"]) {
    if (!(k in c.env)) { saved[k] = process.env[k]; delete process.env[k] }
  }
  try {
    return { name: c.name, input: c, ...attempt(() => core.buildExecutorRuntime(c.executor, c.task, c.config)) }
  } finally {
    for (const [k, v] of Object.entries(saved)) { if (v === undefined) delete process.env[k]; else process.env[k] = v }
  }
})

out.interactive = cases.interactive.map((c) => {
  const run = spawnSync("/opt/node24/bin/node", [join(here, "interactive-child.mjs"), srcDir, JSON.stringify(c)], { input: c.answer, encoding: "utf8", timeout: 30000 })
  if (run.status !== 0) throw new Error(`${c.name}: child exited ${run.status}: ${run.stderr}`)
  return { name: c.name, input: c, ...JSON.parse(run.stdout) }
})

writeFileSync(outPath, JSON.stringify(out, null, 2) + "\n")
console.log(`wrote units: argv=${out.argv.length} runtimes=${out.runtimes.length} interactive=${out.interactive.length}`)
