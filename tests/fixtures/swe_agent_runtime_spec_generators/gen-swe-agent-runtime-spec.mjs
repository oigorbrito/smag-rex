// Generates swe_agent_runtime_spec_parity.json from the donor's swe-agent-runtime-spec.mjs.
// Paths are written relative to the donor's repository root, so the port can compare them without the donor's checkout path.
// Usage: node gen-swe-agent-runtime-spec.mjs cases.json ../swe_agent_runtime_spec_parity.json
import { readFileSync, writeFileSync } from "node:fs"
import path from "node:path"
import * as spec from "/home/user/smag/packages/smag-governance/src/swe-agent-runtime-spec.mjs"

const [, , casesPath, outPath] = process.argv
const cases = JSON.parse(readFileSync(casesPath, "utf8"))
const rel = (p) => path.relative(spec.REPO_ROOT, p)
// Tokens keep the donor's checkout path out of the fixture: "<REPO_ROOT>" stands for spec.REPO_ROOT.
const expand = (v) => (typeof v === "string" ? v.replaceAll("<REPO_ROOT>", spec.REPO_ROOT) : v)
const tokenize = (v) => (typeof v === "string" && v.startsWith(spec.REPO_ROOT + path.sep)
  ? "<REPO_ROOT>/" + path.relative(spec.REPO_ROOT, v).split(path.sep).join("/")
  : v)

const constants = {
  package: spec.SWE_AGENT_PACKAGE,
  pinnedVersion: spec.SWE_AGENT_PINNED_VERSION,
  sourceCommit: spec.SWE_AGENT_SOURCE_COMMIT,
  sourceUrl: spec.SWE_AGENT_SOURCE_URL,
  recommendedSweRexVersion: spec.SWE_AGENT_RECOMMENDED_SWEREX_VERSION,
  minPython: spec.SWE_AGENT_MIN_PYTHON,
  runtimeRoot: rel(spec.SWE_AGENT_RUNTIME_ROOT),
  venvRoot: rel(spec.SWE_AGENT_VENV_ROOT),
  sourceRoot: rel(spec.SWE_AGENT_SOURCE_ROOT),
  runtimeManifest: rel(spec.SWE_AGENT_RUNTIME_MANIFEST),
  managedPythonLinux: rel(spec.sweAgentManagedPython("linux")),
  managedPythonWin32: rel(spec.sweAgentManagedPython("win32")),
}

const resolveRows = cases.resolve.map((c) => {
  const existing = new Set(c.existing ?? [])
  const env = Object.fromEntries(Object.entries(c.env ?? {}).map(([k, v]) => [k, expand(v)]))
  const options = {
    platform: c.platform,
    env,
    exists: (p) => existing.has(rel(p)),
  }
  if (c.managedPython !== undefined) options.managedPython = expand(c.managedPython)
  return { name: c.name, input: c, value: tokenize(spec.resolveSweAgentPython(options)) }
})

const minRows = cases.minimum.map((version) => ({
  input: version,
  value: spec.pythonMeetsSweAgentMinimum(version === "__undefined__" ? undefined : version),
}))

writeFileSync(outPath, JSON.stringify({ constants, resolve: resolveRows, minimum: minRows }, null, 2) + "\n")
console.log(`wrote ${resolveRows.length} resolve rows and ${minRows.length} minimum rows to ${outPath}`)
