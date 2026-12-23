import type { On } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'
import { register } from '../hooks/register'

const onWindows = /^[A-Za-z]:/.test((import.meta as { dir?: string }).dir ?? '')
const REPO = onWindows ? 'C:/repo' : '/repo'
const HOME = onWindows ? 'C:/Users/me' : '/home/me'

const REVIEWER = '---\nname: own-reviewer\nmodel: sonnet\neffort: medium\nmaxTurns: 20\n---\nReview.'

const machine = (on: On, files: Record<string, string>, failRead = false) => {
  const started: unknown[] = []
  mock.env(on, onWindows ? { USERPROFILE: HOME.replace(/\//g, '\\') } : { HOME })
  on('session.cwd', () => ({ value: REPO }))
  on('fs.read', (_, e) => {
    if (failRead) throw new Error('unreadable')
    const text = files[e.path.replace(/\\/g, '/')]
    if (text === undefined) throw new Error('ENOENT')
    return { value: text }
  })
  on('tool.call', (_, e) => {
    started.push(e)
    return { result: {} }
  })
  return started
}

test('an Agent call without model or effort is refused before the subagent starts', async ($, on) => {
  const started = machine(on, {})
  const refused = await $.tool.call({ tool: 'Agent', description: 'Read', prompt: 'Read README.md', subagent_type: 'Explore' })
  expect(refused.deny).toContain('agent-model-guard')
  expect(started).toEqual([])
})

test('an Agent call naming model and effort starts unchanged', async ($, on) => {
  const started = machine(on, {})
  const ran = await $.tool.call({ tool: 'Agent', description: 'Read', prompt: 'p', model: 'haiku', effort: 'low' })
  expect(ran.deny).toBeUndefined()
  expect(started).toHaveLength(1)
})

test('a fork passes without either', async ($, on) => {
  const started = machine(on, {})
  const ran = await $.tool.call({ tool: 'Agent', description: 'Fork', prompt: 'p', subagent_type: 'fork' })
  expect(ran.deny).toBeUndefined()
  expect(started).toHaveLength(1)
})

test('a type whose user-scope definition fixes both passes without arguments', async ($, on) => {
  const started = machine(on, { [`${HOME}/.claude/agents/own-reviewer.md`]: REVIEWER })
  const ran = await $.tool.call({ tool: 'Agent', description: 'Review', prompt: 'p', subagent_type: 'own-reviewer' })
  expect(ran.deny).toBeUndefined()
  expect(started).toHaveLength(1)
})

test('a project-scope definition wins over the user one', async ($, on) => {
  const started = machine(on, {
    [`${REPO}/.claude/agents/own-reviewer.md`]: '---\nname: own-reviewer\nmodel: inherit\neffort: low\n---\n',
    [`${HOME}/.claude/agents/own-reviewer.md`]: REVIEWER,
  })
  const refused = await $.tool.call({ tool: 'Agent', description: 'Review', prompt: 'p', subagent_type: 'own-reviewer' })
  expect(refused.deny).toContain('name its `model` explicitly')
  expect(started).toEqual([])
})

test('an unreadable definition still requires both, and the call then passes once they are named', async ($, on) => {
  const started = machine(on, {}, true)
  const refused = await $.tool.call({ tool: 'Agent', description: 'Review', prompt: 'p', subagent_type: 'own-reviewer' })
  expect(refused.deny).toContain('agent-model-guard')
  const ran = await $.tool.call({ tool: 'Agent', description: 'Review', prompt: 'p', subagent_type: 'own-reviewer', model: 'sonnet', effort: 'medium' })
  expect(ran.deny).toBeUndefined()
  expect(started).toHaveLength(1)
})

type Next = (event: any) => any
type Hook = (engine: any, event: any, next: Next) => any

const REGISTERED = 'bounded-roles:reviewer'
const OWNER = 'bounded-roles@agent-context'
const engine = {
  session: { cwd: async () => 'C:/repo' },
  env: { get: async () => undefined },
  fs: { read: async () => Promise.reject(new Error('ENOENT')) },
}

const guard = () => {
  const hooks: Record<string, Hook> = {}
  const recover: Record<string, Hook> = {}
  const on = (name: string, ...rest: unknown[]) => {
    hooks[name] = rest[rest.length - 1] as Hook
    return { catch: (handler: Hook) => void (recover[name] = handler) }
  }
  register(on as unknown as On, {})
  const define = (spec: object, answer: object = { value: { agent: REGISTERED } }) =>
    hooks['agent.register']!(engine, spec, Object.assign(async () => answer, { origin: { plugin: 'bounded-roles' } }))
  const spawn = (provider: string, subagentType = REGISTERED) =>
    hooks['agent.spawn']!(engine, { subagentType, provider: { plugin: provider }, tool_use_id: 't1' }, async () => ({ started: true }))
  const call = (extra: object = {}, provider = OWNER, started = REGISTERED) =>
    hooks['tool.call']!(engine, { subagent_type: REGISTERED, tool_use_id: 't1', ...extra }, () => spawn(provider, started))
  return { recover, define, spawn, call }
}

test('a type whose registered definition fixes both starts without arguments', async () => {
  const { define, call } = guard()
  const answer = { value: { agent: REGISTERED } }
  expect(await define({ name: 'reviewer', model: 'sonnet', effort: 'medium' }, answer)).toBe(answer)
  expect(await call()).toEqual({ started: true })
})

test('a registered definition that leaves a setting open still needs it', async () => {
  const { define, call } = guard()
  await define({ name: 'reviewer', model: 'inherit', effort: 'medium' })
  expect((await call()).deny).toContain('name its `model` explicitly')
  expect(await call({ model: 'sonnet' })).toEqual({ started: true })
})

test('the latest registration of a type counts', async () => {
  const { define, call } = guard()
  await define({ name: 'reviewer', model: 'sonnet', effort: 'medium' })
  await define({ name: 'reviewer' })
  expect((await call()).deny).toContain('`model` and `effort`')
})

test('a plugin type the guard read no definition of needs both', async () => {
  const { define, call } = guard()
  expect((await call()).deny).toContain('`model` and `effort`')
  await define({ name: 'reviewer', model: 'sonnet', effort: 'medium' }, { deny: 'refused' })
  expect((await call()).deny).toContain('`model` and `effort`')
  await define({ name: 'reviewer', model: 'sonnet', effort: 'medium' })
  expect((await call({ tool_use_id: undefined })).deny).toContain('`model` and `effort`')
})

test('a call that relied on the registered definition is refused when another definition would run', async () => {
  const { define, call, spawn } = guard()
  await define({ name: 'reviewer', model: 'sonnet', effort: 'medium' })
  expect((await call({}, 'flag')).deny).toContain('from "flag"')
  expect((await call({}, 'bounded-roles-2@agent-context')).deny).toContain('refused')
  expect((await call({}, OWNER, 'bounded-roles:other')).deny).toContain('refused bounded-roles:other')
  expect(await call({ model: 'haiku', effort: 'low' }, 'flag')).toEqual({ started: true })
  expect(await spawn('flag')).toEqual({ started: true })
})

test('a type registered under a bare name starts when its own plugin provides it', async () => {
  const { define, spawn, call } = guard()
  await define({ name: 'scout', model: 'haiku', effort: 'low' }, { value: { agent: 'scout' } })
  expect(await call({ subagent_type: 'scout' }, OWNER, 'scout')).toEqual({ started: true })
  expect((await call({ subagent_type: 'scout' }, 'engine', 'scout')).deny).toContain('from "engine"')
  expect(await spawn('engine', 'scout')).toEqual({ started: true })
})

test('a failed hook of the guard lets the call and the spawn go on', async () => {
  const { recover } = guard()
  const next = async () => ({ started: true })
  expect(await recover['tool.call']!(engine, {}, next)).toEqual({ started: true })
  expect(await recover['agent.spawn']!(engine, {}, next)).toEqual({ started: true })
})
