import type { EngineInterface, Register } from 'claude-code'

import { definitionPaths, pinnedBy, pinnedBySpec, UNPINNED, verdict, type Pinned } from './rules'

/**
 * Reads what the definition of a subagent type fixes, from the first definition file that exists. A file that cannot
 * be read counts as absent, so the call must then name both settings itself.
 * @param $ - The engine interface.
 * @param type - The call's `subagent_type`.
 * @returns What the definition fixes.
 */
const pinnedFor = async ($: EngineInterface, type: unknown): Promise<Pinned> => {
  const [cwd, profile, home] = await Promise.all([
    Promise.resolve()
      .then(() => $.session.cwd())
      .catch(() => undefined),
    $.env.get('USERPROFILE').catch(() => undefined),
    $.env.get('HOME').catch(() => undefined),
  ])
  for (const path of definitionPaths(type, { cwd, home: profile || home })) {
    const text = await $.fs.read(path).catch(() => undefined)
    if (typeof text === 'string') return pinnedBy(text)
  }
  return UNPINNED
}

/**
 * A definition a mod registered: its full type name, the plugin that registered it, and what it fixes. The engine names
 * that plugin `<plugin>` here and `<plugin>@<marketplace>` as the provider of a spawn.
 */
type Registered = { type: string; plugin: string; fixed: Pinned }

/**
 * Refuses an Agent tool call that would start a subagent on the session's model or effort by omission. The rule
 * existed only as text in the Agent Context CLAUDE.md, which most calls ignored. Any failure of the guard lets the
 * call run: it never blocks delegation for its own error. A call names a type, not who provides it, so one that relied
 * on a registered definition is checked again at the spawn, which shows whether another definition took its place.
 */
export const register: Register = on => {
  /** The latest definition registered for each type. */
  const registered = new Map<string, Registered>()
  /** The definition each Agent call in flight left a setting to, by tool use. */
  const relying = new Map<string, Registered>()

  on('agent.register', async (_, e, next) => {
    const answer = await next(e)
    if (answer.deny === undefined) {
      const type = answer.value.agent
      registered.set(type, { type, plugin: next.origin.plugin, fixed: pinnedBySpec(e) })
    }
    return answer
  })

  on('agent.spawn', async (_, e, next) => {
    const read = relying.get(e.tool_use_id)
    if (read === undefined || (e.subagentType === read.type && e.provider.plugin.startsWith(`${read.plugin}@`))) return next(e)
    return {
      deny: `agent-model-guard refused ${e.subagentType} from "${e.provider.plugin}": the call relied on the model and effort of ${read.type} from "${read.plugin}". Name \`model\` and \`effort\` explicitly.`,
    }
  }).catch((_, e, next) => next(e))

  on('tool.call', { tool: 'Agent' }, async ($, e, next) => {
    const call = e as { subagent_type?: unknown; model?: unknown; effort?: unknown }
    if (call.subagent_type === 'fork' || verdict(call, UNPINNED) === undefined) return next(e)
    const id = e.tool_use_id
    const read = typeof call.subagent_type === 'string' ? registered.get(call.subagent_type) : undefined
    if (read === undefined || id === undefined) {
      const deny = verdict(call, await pinnedFor($, call.subagent_type))
      return deny === undefined ? next(e) : { deny }
    }
    const deny = verdict(call, read.fixed)
    if (deny !== undefined) return { deny }
    relying.set(id, read)
    try {
      return await next(e)
    } finally {
      relying.delete(id)
    }
  }).catch((_, e, next) => next(e))
}
