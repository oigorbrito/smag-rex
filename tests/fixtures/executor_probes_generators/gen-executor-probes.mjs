// Usage: node gen-executor-probes.mjs <cases.json> <out.json> <bin-dir> <empty-dir>
// Output tokens: <BIN> for the fake-binary directory, <EMPTY> for the empty PATH directory, <EXECPATH> for the
// donor's process.execPath (the Node binary), which the port replaces with sys.executable.
import { readFileSync, writeFileSync } from "node:fs"
import { spawnSync } from "node:child_process"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

const [, , casesPath, outPath, binDir, emptyDir] = process.argv
const here = dirname(fileURLToPath(import.meta.url))
const child = join(here, "probe-child.mjs")
const cases = JSON.parse(readFileSync(casesPath, "utf8"))
const sub = (text) => text.replaceAll("<BIN>", binDir).replaceAll("<EMPTY>", emptyDir)
const tokenize = (text) => text.replaceAll(binDir, "<BIN>").replaceAll(emptyDir, "<EMPTY>")

const rows = []
for (const c of cases) {
  const env = Object.fromEntries(Object.entries(c.env).map(([k, v]) => [k, sub(v)]))
  const run = spawnSync("/opt/node24/bin/node", [child, JSON.stringify({ only: c.only, includeExperimental: c.includeExperimental, context: c.context })], { env, encoding: "utf8", timeout: 60000 })
  if (run.status !== 0) throw new Error(`${c.name}: donor exited ${run.status}: ${run.stderr}`)
  const discovered = JSON.parse(run.stdout).map((entry) => ({
    ...entry,
    command: entry.id === "smag-native" ? "<EXECPATH>" : tokenize(entry.command),
  }))
  rows.push({ name: c.name, input: c, expected: discovered })
}
writeFileSync(outPath, JSON.stringify(rows, null, 2) + "\n")
console.log(`wrote ${rows.length} rows to ${outPath}`)
