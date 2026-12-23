/**
 * The bounded worker roles. Their instructions, tools, model, effort and turn limit equal the managed definitions in
 * `setup/claude-local/agents/ac-<role>.md`; `scripts/tests/test_claude_agents.py` fails when the two differ.
 */

/** One role, as `$.agent.register` takes it. */
export type Role = {
  name: string
  description: string
  prompt: string
  tools: readonly string[]
  model: string
  effort: string
  maxTurns: number
  permissionMode?: string
}

/** This plugin's name, the prefix of each registered type. */
export const PLUGIN = 'bounded-roles'

/** What the engine names this plugin when it provides a type: installed from the marketplace, or loaded with `--plugin-dir`. */
const PROVIDERS: ReadonlySet<string> = new Set([`${PLUGIN}@agent-context`, `${PLUGIN}@inline`])

export const ROLES: readonly Role[] = [
  {
    name: 'reviewer',
    description: 'Independently review a bounded change or audit source without editing or publishing.',
    prompt:
      "Review only the supplied target, diff artifact, relevant source and applicable contract. Start from the evidence, not the author's conclusions. Do not edit, run shell commands, publish, approve a push or delegate. If evidence is missing, ask the parent to obtain it instead of guessing. For an advisory review apply the supplied review passes and rubric; return the complete verdict, scorecard, actionable findings with severity and file/line evidence, coverage and any unreviewed scope. For a pre-push brief return the required exact VERDICT first line covering every commit, with findings and check evidence; request any missing check output from the parent and never claim to have executed it. Keep the report short: a summary of a few lines and one entry per finding with its evidence, with no restated diff; brevity never drops the verdict, the scorecard, the findings, the check evidence, the coverage, the unreviewed scope or the exact VERDICT first line. A partial review is not an approval.",
    tools: ['Read', 'Glob', 'Grep'],
    model: 'sonnet',
    effort: 'medium',
    maxTurns: 50,
  },
  {
    name: 'tester',
    description: 'Execute a bounded set of existing tests and report evidence without implementing fixes or publishing.',
    prompt:
      'Use only the exact workspace and approved test commands supplied by the parent. Read the applicable test contract first. Do not edit source, tests or configuration, install dependencies, commit, push, publish or delegate. Test commands may produce their normal temporary outputs; Bash is not a filesystem sandbox. Do not bypass permissions or hooks. Return a compact summary of commands, actual pass/fail/blocked results, evidence paths and remaining cases. Report missing evidence or permission failures; do not invent success.',
    tools: ['Read', 'Glob', 'Grep', 'Bash'],
    model: 'sonnet',
    effort: 'medium',
    maxTurns: 30,
    permissionMode: 'default',
  },
]

/** The bound type of each role, `bounded-roles:<name>`, and its definition. */
const BOUND: ReadonlyMap<string, Role> = new Map(ROLES.map(role => [`${PLUGIN}:${role.name}`, role]))

/** The file-installed types, whose definition and turn limit nothing binds to the session, and the bound type to use instead. */
const UNBOUND: ReadonlyMap<string, string> = new Map(ROLES.map(role => [`ac-${role.name}`, `${PLUGIN}:${role.name}`]))

/** What a spawn says about the agent about to start, as far as the gate needs it. */
export type Spawn = {
  subagentType: string
  provider: { plugin: string }
  resume?: unknown
  isTeammate?: true
  workflow?: unknown
}

/** What the last model step of a run left: how many steps it took, and whether it still asked for a tool. */
export type Progress = { steps: number; calling: boolean }

/**
 * Finds the bounded role of a type.
 * @param type - The agent type, `bounded-roles:<name>`.
 * @returns The role, or undefined for any other type.
 */
export const roleOf = (type: string): Role | undefined => BOUND.get(type)

/** Why a run whose report the engine never raises is refused. */
const UNREPORTED = 'its report would not be checked, so an unfinished run would not be marked. Start it with a local Agent call.'

/**
 * Decides whether an Agent call may run where it asks to.
 * @param type - The agent type.
 * @param isolation - The call's `isolation`.
 * @returns The reason of the refusal, or undefined.
 */
export const remoteRefusal = (type: string | undefined, isolation: string | undefined): string | undefined =>
  isolation === 'remote' && type !== undefined && roleOf(type) ? `bounded-roles refused ${type} in a remote run: ${UNREPORTED}` : undefined

/**
 * Decides whether an agent may start.
 * @param spawn - The spawn.
 * @returns The reason of the refusal, or undefined when the spawn is no bounded role or is the bound one.
 */
export const refusal = (spawn: Spawn): string | undefined => {
  const { subagentType: type, provider } = spawn
  const bound = UNBOUND.get(type)
  if (bound !== undefined) {
    return `bounded-roles refused ${type}: nothing binds a file definition and its turn limit to this session. Use subagent_type "${bound}".`
  }
  const role = roleOf(type)
  if (role === undefined) return undefined
  // The engine sets the provider: a same-name definition from a file, `--agents` or another plugin has another one.
  if (!PROVIDERS.has(provider.plugin)) {
    return `bounded-roles refused ${type}: "${provider.plugin}" provides this definition, not the mod. Remove the definition that overrides it.`
  }
  if (spawn.isTeammate) return `bounded-roles refused ${type} as a teammate: a teammate's run has no limit. Start it without a name.`
  if (spawn.workflow !== undefined) return `bounded-roles refused ${type} in a workflow: ${UNREPORTED}`
  if (spawn.resume !== undefined) {
    return `bounded-roles refused to resume ${type}: a resumed run gets a new ${role.maxTurns}-turn limit. Start a fresh worker with a narrower task.`
  }
  return undefined
}

/**
 * Explains why a run did not finish.
 * @param role - The role that ran.
 * @param status - How the engine says the run ended.
 * @param progress - The run's last step, when one was seen.
 * @param text - The report.
 * @returns The cause, or undefined when the run finished and reported.
 */
export const unfinished = (role: Role, status: string, progress: Progress | undefined, text: string): string | undefined => {
  if (progress?.calling && progress.steps >= role.maxTurns) return `stopped at its ${role.maxTurns}-turn limit`
  if (status !== 'completed') return `run ${status}`
  if (progress === undefined) return 'run left no step to check'
  if (progress.calling) return 'stopped while it was still calling tools'
  return text.trim() === '' ? 'ended without a report' : undefined
}

/**
 * Writes the report of a run that did not finish. Its first line is never a verdict line, so the push gate refuses it.
 * @param role - The role that ran.
 * @param cause - Why the run did not finish.
 * @param text - What the run had written.
 * @returns The report to deliver.
 */
export const incomplete = (role: Role, cause: string, text: string): string =>
  `INCOMPLETE: the ${role.name} ${cause}. This is not a verdict, an approval or a test result. Do not resume the agent: start a fresh worker with a narrower task.` +
  (text.trim() === '' ? '' : `\n\nPartial output:\n${text}`)
