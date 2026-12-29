// Runs the donor's interactiveExecutorSelect in a fresh process. The answer comes on stdin, as in a terminal.
import { pathToFileURL } from "node:url"
import { join } from "node:path"
const [, , srcDir, raw] = process.argv
const c = JSON.parse(raw)
const core = await import(pathToFileURL(join(srcDir, "smag-core.mjs")).href)
const chunks = []
const stderrChunks = []
const write = process.stdout.write.bind(process.stdout)
const writeErr = process.stderr.write.bind(process.stderr)
process.stdout.write = (chunk) => { chunks.push(String(chunk)); return true }
process.stderr.write = (chunk) => { stderrChunks.push(String(chunk)); return true }
const selected = await core.interactiveExecutorSelect(c.discovered, c.task, c.cwd)
process.stdout.write = write
process.stderr.write = writeErr
write(JSON.stringify({ selectedId: selected ? selected.id : null, stdout: chunks.join(""), stderr: stderrChunks.join("") }))
