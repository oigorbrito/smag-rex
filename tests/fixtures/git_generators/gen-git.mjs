import { writeFileSync, mkdirSync, rmSync, existsSync, readdirSync, lstatSync, readFileSync, readlinkSync, symlinkSync, chmodSync } from "node:fs"
import { execFileSync } from "node:child_process"
import path from "node:path"
import { createHash } from "node:crypto"
import * as G from "/home/user/smag/packages/smag-governance/src/git.mjs"
const OUT = process.argv[2]
const WORK = process.argv[3]
const ID = { GIT_AUTHOR_NAME: "t", GIT_AUTHOR_EMAIL: "t@example.invalid", GIT_COMMITTER_NAME: "t", GIT_COMMITTER_EMAIL: "t@example.invalid", GIT_AUTHOR_DATE: "2020-01-01T00:00:00Z", GIT_COMMITTER_DATE: "2020-01-01T00:00:00Z", GIT_CONFIG_NOSYSTEM: "1", HOME: WORK }
const sh = (cwd, args) => execFileSync("git", args, { cwd, env: { ...process.env, ...ID }, stdio: ["ignore", "pipe", "pipe"] }).toString()

function snapshot(root) {
  const out = {}
  const walk = (dir, rel) => {
    for (const name of readdirSync(dir).sort()) {
      if (rel === "" && name === ".git") { out[".git"] = "dir"; continue }
      const full = path.join(dir, name)
      const r = rel ? rel + "/" + name : name
      const st = lstatSync(full)
      if (st.isSymbolicLink()) out[r] = "link:" + readlinkSync(full)
      else if (st.isDirectory()) { out[r] = "dir"; walk(full, r) }
      else out[r] = "file:" + createHash("sha256").update(readFileSync(full)).digest("hex") + ":" + ((st.mode & 0o111) ? "x" : "-")
    }
  }
  if (existsSync(root)) walk(root, "")
  return out
}
function applySteps(steps, root) {
  for (const s of steps) {
    const p = (r) => path.join(root, r)
    if (s.op === "write") { mkdirSync(path.dirname(p(s.path)), { recursive: true }); writeFileSync(p(s.path), s.content) }
    else if (s.op === "mkdir") mkdirSync(p(s.path), { recursive: true })
    else if (s.op === "delete") rmSync(p(s.path), { recursive: true, force: true })
    else if (s.op === "symlink") { mkdirSync(path.dirname(p(s.path)), { recursive: true }); symlinkSync(s.target, p(s.path)) }
    else if (s.op === "chmod") chmodSync(p(s.path), s.mode)
    else if (s.op === "git") sh(root, s.args)
    else if (s.op === "commit") { if (!existsSync(path.join(root, ".git"))) sh(root, ["init", "-q"]); sh(root, ["add", "-A"]); sh(root, ["commit", "-q", "-m", s.message ?? "init", "--allow-empty"]) }
    else throw new Error("unknown step " + s.op)
  }
}
const sub = (v, ctx) => (typeof v === "string" ? v.replaceAll("<SRC>", ctx.SRC).replaceAll("<DST>", ctx.DST).replaceAll("<ROOT>", ctx.ROOT) : Array.isArray(v) ? v.map((x) => sub(x, ctx)) : v && typeof v === "object" ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, sub(x, ctx)])) : v)
const FN = { listChangedFiles: G.listChangedFiles, backupDirectory: G.backupDirectory, restoreDirectory: G.restoreDirectory, applyPromotion: G.applyPromotion, isGitRepo: G.isGitRepo, copyWorkspaceTree: G.copyWorkspaceTree, createWorkspaceBaselineIndex: G.createWorkspaceBaselineIndex, listChangedFilesAgainstBaselineIndex: G.listChangedFilesAgainstBaselineIndex }

const SCN = JSON.parse(readFileSync(new URL("./scenarios.json", import.meta.url), "utf8"))
const rows = []
for (const sc of SCN.filter((s) => s.kind === "scenario")) {
  const ROOT = path.join(WORK, sc.id)
  rmSync(ROOT, { recursive: true, force: true })
  mkdirSync(ROOT, { recursive: true })
  const ctx = { ROOT, SRC: path.join(ROOT, "src"), DST: path.join(ROOT, "dst") }
  if (sc.dstOverride) ctx.DST = sub(sc.dstOverride, ctx)
  mkdirSync(ctx.SRC, { recursive: true })
  applySteps(sub(sc.setup ?? [], ctx), ctx.SRC)
  if (sc.prepare) {
    mkdirSync(ctx.DST, { recursive: true })
    applySteps(sub(sc.prepare.target ?? [], ctx), ctx.DST)
    applySteps(sub(sc.prepare.staging ?? [], ctx), ctx.SRC)
  }
  const results = []
  for (const a of sc.actions) {
    if (a.step) { applySteps(sub([a.step], ctx), a.in === "dst" ? ctx.DST : ctx.SRC); results.push({ step: true }); continue }
    if (a.out) {
      try { results.push({ out: sh(sub(a.cwd, ctx), sub(a.args, ctx)).trim(), code: 0 }) }
      catch (e) { results.push({ out: "", code: e.status }) }
      continue
    }
    try {
      const value = await FN[a.fn](...sub(a.args, ctx))
      results.push({ value: JSON.parse(JSON.stringify(value ?? null)) })
    } catch (e) { results.push({ error: e.message.split("\n")[0] }) }
  }
  rows.push({ id: sc.id, results, src: snapshot(ctx.SRC), dst: snapshot(ctx.DST) })
  console.log(sc.id, JSON.stringify(results).slice(0, 160))
}
writeFileSync(OUT, JSON.stringify({ generator: "git.mjs (runGit via process.mjs minimal env) on real git " + "2.43.0" + " repositories", rows }, null, 1) + "\n")
process.exit(0)
