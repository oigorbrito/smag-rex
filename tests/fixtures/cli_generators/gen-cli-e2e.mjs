// Usage: node gen-cli-e2e.mjs <cases.json> <out.json> <bin-dir> <empty-dir> <scratch-root>
// Builds two git templates (with and without .smag/config.json), runs each scenario through the donor's real main in a
// fresh copy of its template, and records exit code, stdout and stderr. Workspace paths are tokenised as <WS>.
import { readFileSync, writeFileSync, mkdirSync, rmSync, cpSync, existsSync } from "node:fs"
import { spawnSync } from "node:child_process"
import { join, dirname } from "node:path"
import { fileURLToPath } from "node:url"

const [, , casesPath, outPath, binDir, emptyDir, root] = process.argv
const here = dirname(fileURLToPath(import.meta.url))
const cases = JSON.parse(readFileSync(casesPath, "utf8"))
const sub = (text) => text.replaceAll("<BIN>", binDir).replaceAll("<EMPTY>", emptyDir)

function git(cwd, args) {
  const r = spawnSync("git", args, { cwd, encoding: "utf8", env: { PATH: process.env.PATH, HOME: root } })
  if (r.status !== 0) throw new Error(`git ${args.join(" ")} failed: ${r.stderr}`)
}
const templates = {}
for (const [name, config] of [["codex", { executor: "codex" }], ["bare", null]]) {
  const dir = join(root, `template-${name}`)
  rmSync(dir, { recursive: true, force: true })
  mkdirSync(dir, { recursive: true })
  git(dir, ["init", "-q", "."])
  if (config) { mkdirSync(join(dir, ".smag")); writeFileSync(join(dir, ".smag", "config.json"), JSON.stringify(config)) }
  writeFileSync(join(dir, "README.md"), "hi\n")
  git(dir, ["add", "-A"])
  git(dir, ["-c", "user.name=fixture", "-c", "user.email=fixture@invalid", "commit", "-qm", "init"])
  templates[name] = dir
}

const rows = []
for (const c of cases) {
  const work = join(root, "runs", c.name)
  rmSync(work, { recursive: true, force: true })
  cpSync(templates[c.template], work, { recursive: true })
  for (const [file, content] of Object.entries(c.files ?? {})) {
    writeFileSync(join(work, file), typeof content === "string" ? content : JSON.stringify(content))
  }
  const env = Object.fromEntries(Object.entries(c.env).map(([k, v]) => [k, sub(v)]))
  const run = spawnSync("/opt/node24/bin/node", [join(here, "donor-main-child.mjs"), JSON.stringify(c.argv)],
    { cwd: work, env, input: "", encoding: "utf8", timeout: 120000 })
  const tokenize = (text) => text.replaceAll(work, "<WS>")
  rows.push({ name: c.name, argv: c.argv, exit: run.status, stdout: tokenize(run.stdout), stderr: tokenize(run.stderr) })
}
writeFileSync(outPath, JSON.stringify(rows, null, 2) + "\n")
console.log(`wrote ${rows.length} scenario rows to ${outPath}`)
