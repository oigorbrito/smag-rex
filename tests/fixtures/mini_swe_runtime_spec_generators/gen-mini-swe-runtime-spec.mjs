// Generates mini_swe_runtime_spec_parity.json from the donor's mini-swe-runtime-spec.mjs.
// Repository paths are tokenized as "<REPO_ROOT>/...". Usage: node gen-mini-swe-runtime-spec.mjs cases.json out.json
import { readFileSync, writeFileSync } from "node:fs"
import path from "node:path"
import * as spec from "/home/user/smag/packages/smag-governance/src/mini-swe-runtime-spec.mjs"

const [, , casesPath, outPath] = process.argv
const cases = JSON.parse(readFileSync(casesPath, "utf8"))
const rel = (p) => path.relative(spec.REPO_ROOT, p).split(path.sep).join("/")
const expand = (v) => (typeof v === "string" ? v.replaceAll("<REPO_ROOT>", spec.REPO_ROOT) : v)
const tokenize = (v) => (typeof v === "string" && v.startsWith(spec.REPO_ROOT + path.sep)
  ? "<REPO_ROOT>/" + rel(v) : v)

const constants = {
  package: spec.MINI_SWE_PACKAGE,
  pinnedVersion: spec.MINI_SWE_PINNED_VERSION,
  minPython: spec.MINI_SWE_MIN_PYTHON,
  runtimeRoot: rel(spec.MINI_SWE_RUNTIME_ROOT),
  venvRoot: rel(spec.MINI_SWE_VENV_ROOT),
  runtimeManifest: rel(spec.MINI_SWE_RUNTIME_MANIFEST),
  managedPythonLinux: rel(spec.miniSweManagedPython("linux")),
  managedPythonWin32: rel(spec.miniSweManagedPython("win32")),
}

const resolveRows = cases.resolve.map((c) => {
  const existing = new Set(c.existing ?? [])
  const env = Object.fromEntries(Object.entries(c.env ?? {}).map(([k, v]) => [k, expand(v)]))
  const options = { platform: c.platform, env, exists: (p) => existing.has(rel(p)) }
  if (c.managedPython !== undefined) options.managedPython = expand(c.managedPython)
  return { name: c.name, input: c, value: tokenize(spec.resolveMiniSwePython(options)) }
})

const minRows = cases.minimum.map((version) => ({
  input: version,
  value: spec.pythonMeetsMiniSweMinimum(version === "__undefined__" ? undefined : version),
}))

writeFileSync(outPath, JSON.stringify({ constants, resolve: resolveRows, minimum: minRows }, null, 2) + "\n")
console.log(`wrote ${resolveRows.length} resolve rows and ${minRows.length} minimum rows to ${outPath}`)
