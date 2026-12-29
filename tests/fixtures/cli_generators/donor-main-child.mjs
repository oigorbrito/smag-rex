// Runs the donor's real CLI entry (main) in a fresh process for one scenario. argv is a JSON array in argv[2].
import { main } from "/home/user/smag/packages/smag-governance/src/smag-core.mjs"
await main(JSON.parse(process.argv[2]))
process.exit(process.exitCode ?? 0)
