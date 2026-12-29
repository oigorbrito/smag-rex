// Usage: node gen-config.mjs <cases.json> <out.json> <scratch-root>
// Runs the donor's resolveProfile and loadConfig on real temp workspaces and writes the outcomes.
import { readFileSync, writeFileSync, mkdirSync, rmSync } from "node:fs"
import path from "node:path"
import { resolveProfile } from "/home/user/smag/packages/smag-governance/src/profiles.mjs"
import { loadConfig } from "/home/user/smag/packages/smag-governance/src/config.mjs"

const [, , casesPath, outPath, root] = process.argv
const cases = JSON.parse(readFileSync(casesPath, "utf8"))
const plain = (v) => JSON.parse(JSON.stringify(v))
const attempt = async (fn) => { try { return { value: plain(await fn()) } } catch (error) { return { threw: error.constructor.name } } }

const profiles = []
for (const name of cases.profiles) {
  profiles.push({ name, ...(await attempt(() => { const r = resolveProfile(name); return { resolvedName: r.resolvedName, wasUnknown: r.wasUnknown, wasAlias: r.wasAlias, policy: r.profile?.policy ?? null } })) })
}

const configs = []
for (const c of cases.configs) {
  const dir = path.join(root, c.name)
  rmSync(dir, { recursive: true, force: true })
  mkdirSync(path.join(dir, ".smag"), { recursive: true })
  if (c.raw !== undefined) writeFileSync(path.join(dir, ".smag", "config.json"), c.raw)
  else if (c.file !== null) writeFileSync(path.join(dir, ".smag", "config.json"), JSON.stringify(c.file))
  const outcome = await attempt(() => loadConfig(dir))
  if (outcome.value) outcome.value = JSON.parse(JSON.stringify(outcome.value).replaceAll(dir, "<WS>"))
  configs.push({ name: c.name, ...outcome })
}

// A config file that is not JSON: the donor throws a SyntaxError from JSON.parse.
const badDir = path.join(root, "malformed-json")
rmSync(badDir, { recursive: true, force: true })
mkdirSync(path.join(badDir, ".smag"), { recursive: true })
writeFileSync(path.join(badDir, ".smag", "config.json"), "{not json")
configs.push({ name: "malformed-json", ...(await attempt(() => loadConfig(badDir))) })

writeFileSync(outPath, JSON.stringify({ profiles, configs }, null, 2) + "\n")
console.log(`wrote ${profiles.length} profile rows and ${configs.length} config rows`)
