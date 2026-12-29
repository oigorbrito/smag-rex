// Runs the donor's discoverExecutors once, in a fresh process, so module-level resolution (resolveMiniSwePython,
// resolveSweAgentPython) sees exactly the case environment. Prints the discovered array as JSON.
import { discoverExecutors } from "/home/user/smag/packages/smag-governance/src/executor-discovery.mjs"

const input = JSON.parse(process.argv[2])
const result = await discoverExecutors({ only: input.only, includeExperimental: input.includeExperimental, context: input.context })
process.stdout.write(JSON.stringify(result))
