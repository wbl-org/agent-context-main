/** What an Agent tool call names, as far as the guard reads it. */
export type AgentCall = {
  subagent_type?: unknown
  model?: unknown
  effort?: unknown
}

/** Which settings a subagent type's own definition already fixes, so the call need not name them. */
export type Pinned = { model: boolean; effort: boolean }

/** A type whose definition fixes nothing, or whose definition could not be read. */
export const UNPINNED: Pinned = { model: false, effort: false }

/** A subagent type the guard may look up as `<folder>/.claude/agents/<type>.md`; a mod's `<plugin>:<agent>` or a path is never looked up. */
const DEFINITION_NAME = /^[A-Za-z0-9_-]{1,64}$/

/** A non-empty string argument: the Agent tool leaves an unset field out, and a blank one means nothing. */
const named = (value: unknown): boolean => typeof value === 'string' && value.trim() !== ''

/**
 * Names the definition files the engine would read for a subagent type, project scope first, as Claude Code does.
 * @param type - The call's `subagent_type`.
 * @param folders - The session's folder and the user's home, either absent when unknown.
 * @returns The candidate paths, none for a built-in-looking name that cannot be a file, such as a plugin's.
 */
export const definitionPaths = (type: unknown, folders: { cwd?: string; home?: string }): string[] => {
  if (typeof type !== 'string' || !DEFINITION_NAME.test(type)) return []
  return [folders.cwd, folders.home]
    .filter((folder): folder is string => typeof folder === 'string' && folder !== '')
    .map(folder => `${folder.replace(/\\/g, '/').replace(/\/+$/, '')}/.claude/agents/${type}.md`)
}

/**
 * Reads which of `model` and `effort` an agent definition's frontmatter fixes. `model: inherit` fixes nothing: it is
 * the parent's model, the very default the guard exists to make explicit.
 * @param text - The whole definition file.
 * @returns What it fixes; nothing when it has no frontmatter.
 */
export const pinnedBy = (text: string): Pinned => {
  const match = /^\uFEFF?---\r?\n([\s\S]*?)\r?\n---(\r?\n|$)/.exec(text)
  if (!match) return UNPINNED
  const value = (key: string): string => {
    const line = new RegExp(`^${key}:[ \\t]*(.*)$`, 'm').exec(match[1] ?? '')
    return (line?.[1] ?? '').trim().replace(/^(['"])(.*)\1$/, '$2').trim()
  }
  const model = value('model')
  return { model: model !== '' && model.toLowerCase() !== 'inherit', effort: value('effort') !== '' }
}

/**
 * Reads which of `model` and `effort` the definition a mod registers fixes, by the same rule as a definition file.
 * @param spec - The registered definition.
 * @returns What it fixes.
 */
export const pinnedBySpec = (spec: { model?: unknown; effort?: unknown }): Pinned => ({
  model: named(spec.model) && String(spec.model).trim().toLowerCase() !== 'inherit',
  effort: named(spec.effort) || typeof spec.effort === 'number',
})

/**
 * Decides whether an Agent tool call may start its subagent. A fork always runs on the parent's model and effort by
 * design, so it passes; any other call must name `model` and `effort`, unless the type's definition fixes them, as those
 * of `bounded-roles:reviewer` and `bounded-roles:tester` do: an explicit `model` there would override the definition.
 * @param call - The Agent tool input.
 * @param pinned - What the type's definition fixes.
 * @returns The refusal the model reads, or undefined when the call passes.
 */
export const verdict = (call: AgentCall, pinned: Pinned): string | undefined => {
  if (call.subagent_type === 'fork') return undefined
  const missing = [
    ...(named(call.model) || pinned.model ? [] : ['`model`']),
    ...(named(call.effort) || pinned.effort ? [] : ['`effort`']),
  ]
  if (missing.length === 0) return undefined
  return [
    `agent-model-guard refused this subagent: name its ${missing.join(' and ')} explicitly, so it never silently inherits the session's.`,
    'Agent Context rule (CLAUDE.md, Subagents): `haiku` or the `Explore` type to read, `sonnet` to review, test or edit, `opus` only for design, and a full-tier Agent Context pre-push review on the session\'s own model; effort `low` for mechanical work, `medium` by default, `high` only when needed.',
    'A fork (`subagent_type: "fork"`), or a subagent type whose definition fixes them (such as `bounded-roles:reviewer`), needs neither. Retry the same call with them.',
  ].join('\n')
}
