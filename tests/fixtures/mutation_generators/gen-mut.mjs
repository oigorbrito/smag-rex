import { promises as fs } from "node:fs"
import path from "node:path"
import { writeFileSync, readFileSync } from "node:fs"
import { runMutationAdequacyGate } from "/home/user/smag/packages/smag-governance/src/mutation-adequacy.mjs"
import { SimpleMutationProvider } from "/home/user/smag/packages/smag-governance/src/simple-mutation-provider.mjs"
const [scenFile, workDir, outFile] = process.argv.slice(2)
const scenarios = JSON.parse(readFileSync(scenFile, "utf8"))
const rows = []
for (const sc of scenarios) {
  const root = path.join(workDir, sc.id)
  await fs.rm(root, { recursive: true, force: true })
  await fs.mkdir(root, { recursive: true })
  for (const [rel, body] of Object.entries(sc.files ?? {})) {
    if (body && typeof body === "object" && body.symlink) { await fs.mkdir(path.dirname(path.join(root, rel)), { recursive: true }); await fs.symlink(body.symlink, path.join(root, rel)); continue }
    await fs.mkdir(path.dirname(path.join(root, rel)), { recursive: true })
    await fs.writeFile(path.join(root, rel), body)
  }
  const provider = sc.provider === "none" ? null : new SimpleMutationProvider()
  const prepared = provider ? (await provider.prepareMutation(sc.input, root)).map((m) => ({ mutationClass: m.mutationClass, targetArtifact: m.targetArtifact, behaviorClaim: m.behaviorClaim, acceptanceCheck: m.acceptanceCheck, _original: m._original, _replacement: m._replacement, _position: m._position })) : null
  let outcome
  try {
    const r = await runMutationAdequacyGate(sc.input, root, provider)
    outcome = { status: r.status, reason: r.reason ?? null, evidence: (r.evidence ?? []).map(({ mutationId, durationMs, ...rest }) => rest) }
  } catch (e) {
    outcome = { threw: e.message.split("\n")[0] }
  }
  rows.push({ id: sc.id, scenario: sc, prepared, outcome })
  console.log(sc.id, JSON.stringify(outcome).slice(0, 140))
}
writeFileSync(outFile, JSON.stringify({ generator: "mutation-adequacy.mjs runMutationAdequacyGate + simple-mutation-provider.mjs", rows }, null, 1) + "\n")
process.exit(0)
