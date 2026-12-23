import type { Register } from 'claude-code'

import { incomplete, type Progress, refusal, remoteRefusal, ROLES, roleOf, unfinished } from './roles'

/** The tool a subagent hands its report back with where the session uses one: a last step that calls it is a finished run. */
const HANDBACK = 'SubagentHandback'

/** Registers the bounded roles, refuses every other form of them, and marks the report of an unfinished run as incomplete. */
export const register: Register = on => {
  /** The last step of each subagent run that has not reported yet, by agent id. */
  const runs = new Map<string, Progress>()
  /** The Agent calls in flight that asked for a remote run: a spawn names the resolved type but not its isolation. */
  const remote = new Set<string>()

  // A role that does not register is an unknown type, which the Agent tool refuses.
  on('session.start', async ($, e, next) => {
    for (const role of ROLES) await $.agent.register(role)
    return next(e)
  }).catch((_, e, next) => next(e))

  on('agent.spawn', async (_, e, next) => {
    const deny = refusal(e) ?? remoteRefusal(e.subagentType, remote.has(e.tool_use_id) ? 'remote' : undefined)
    return deny === undefined ? next(e) : { deny }
  }).catch((_, e, next) => (roleOf(e.subagentType) ? { deny: 'bounded-roles could not check this role; use another worker.' } : next(e)))

  on('tool.call', { tool: 'Agent' }, async (_, e, next) => {
    const deny = remoteRefusal(e.subagent_type, e.isolation)
    if (deny !== undefined) return { deny }
    if (e.isolation !== 'remote' || e.tool_use_id === undefined) return next(e)
    remote.add(e.tool_use_id)
    try {
      return await next(e)
    } finally {
      remote.delete(e.tool_use_id)
    }
  })

  on('turn.step', async function* (_, e, next) {
    const step = yield* next(e)
    if (e.agentId !== undefined) {
      const names = step.toolUses.map(use => use.name)
      runs.set(e.agentId, { steps: e.index + 1, calling: names.length > 0 && !names.includes(HANDBACK) })
    }
    return step
  })

  on('agent.report', async (_, e, next) => {
    const progress = runs.get(e.agentId)
    runs.delete(e.agentId)
    const role = roleOf(e.subagentType)
    if (role === undefined) return next(e)
    const cause = unfinished(role, e.status, progress, e.text)
    return next(cause === undefined ? e : { ...e, text: incomplete(role, cause, e.text) })
  }).catch((_, e, next) =>
    roleOf(e.subagentType) ? next({ ...e, text: 'INCOMPLETE: bounded-roles could not check this run. It is not a verdict or an approval.' }) : next(e),
  )
}
