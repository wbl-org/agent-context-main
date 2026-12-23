import type { On } from 'claude-code'
import { expect, test } from 'claude-code/testing'

import { register } from '../hooks/register'
import { ROLES } from '../hooks/roles'

type Next = (event: any) => any
type Hook = (engine: any, event: any, next: Next) => any

const MOD = { plugin: 'bounded-roles@agent-context' }
const REVIEWER = 'bounded-roles:reviewer'

const mod = () => {
  const hooks: Record<string, Hook> = {}
  const recover: Record<string, Hook> = {}
  const on = (name: string, ...rest: unknown[]) => {
    hooks[name] = rest[rest.length - 1] as Hook
    return { catch: (handler: Hook) => void (recover[name] = handler) }
  }
  register(on as unknown as On, {})
  const step = async (agentId: string | undefined, index: number, tools: string[]) => {
    const result = { toolUses: tools.map(name => ({ name })) }
    const stream = hooks['turn.step']!({}, { agentId, index }, async function* () { return result })
    let item = await stream.next()
    while (!item.done) item = await stream.next()
    return item.value === result
  }
  const report = async (subagentType: string, text: string, agentId = 'a1', status = 'completed') =>
    (await hooks['agent.report']!({}, { agentId, subagentType, status, text }, async event => event)).text as string
  const spawn = (event: object) => hooks['agent.spawn']!({}, event, async () => ({ started: true }))
  return { hooks, recover, step, report, spawn }
}

test('a session start registers every role as written', async () => {
  const registered: unknown[] = []
  const { hooks } = mod()
  const engine = { agent: { register: async (role: unknown) => void registered.push(role) } }
  expect(await hooks['session.start']!(engine, {}, async () => 'started')).toBe('started')
  expect(registered).toEqual([...ROLES])
})

test('the mod starts its own role and refuses the same name from elsewhere', async () => {
  const { spawn } = mod()
  expect(await spawn({ subagentType: REVIEWER, provider: MOD })).toEqual({ started: true })
  expect((await spawn({ subagentType: REVIEWER, provider: { plugin: 'flag' } })).deny).toContain('"flag" provides')
  expect((await spawn({ subagentType: 'ac-reviewer', provider: { plugin: 'engine' } })).deny).toContain(REVIEWER)
  expect(await spawn({ subagentType: 'general-purpose', provider: { plugin: 'engine' } })).toEqual({ started: true })
})

test('an Agent call that asks for a remote run of a role is refused', async () => {
  const { hooks } = mod()
  const call = (event: object) => hooks['tool.call']!({}, event, async () => 'ran')
  expect((await call({ subagent_type: REVIEWER, isolation: 'remote' })).deny).toContain('remote run')
  expect(await call({ subagent_type: REVIEWER })).toBe('ran')
})

test('a remote run is refused at the spawn when the call spelled the type another way', async () => {
  const { hooks, spawn } = mod()
  const started = { subagentType: REVIEWER, provider: MOD, tool_use_id: 't1' }
  const answer = await hooks['tool.call']!({}, { subagent_type: 'Bounded-Roles:Reviewer', isolation: 'remote', tool_use_id: 't1' }, () => spawn(started))
  expect(answer.deny).toContain('remote run')
  expect(await spawn(started)).toEqual({ started: true })
})

test('a failed check refuses a bounded role and leaves other agents alone', async () => {
  const { recover } = mod()
  const next = async () => ({ started: true })
  expect((await recover['agent.spawn']!({}, { subagentType: REVIEWER }, next)).deny).toContain('could not check')
  expect(await recover['agent.spawn']!({}, { subagentType: 'Explore' }, next)).toEqual({ started: true })
  const event = { subagentType: REVIEWER, text: 'VERDICT: APPROVE' }
  expect((await recover['agent.report']!({}, event, async e => e)).text).toMatch(/^INCOMPLETE:/)
  expect((await recover['agent.report']!({}, { ...event, subagentType: 'Explore' }, async e => e)).text).toBe('VERDICT: APPROVE')
})

test('a finished review passes through unchanged, handed back by text or by tool', async () => {
  const { step, report } = mod()
  expect(await step('a1', 0, ['Read'])).toBe(true)
  await step('a1', 1, [])
  expect(await report(REVIEWER, 'VERDICT: APPROVE')).toBe('VERDICT: APPROVE')
  await step('a2', 0, ['SubagentHandback'])
  expect(await report(REVIEWER, 'VERDICT: APPROVE', 'a2')).toBe('VERDICT: APPROVE')
})

test('a review cut at its turn limit is marked incomplete', async () => {
  const { step, report } = mod()
  for (let index = 0; index < 50; index++) await step('a1', index, ['Read'])
  expect(await report(REVIEWER, 'VERDICT: APPROVE')).toMatch(/^INCOMPLETE: the reviewer stopped at its 50-turn limit/)
})

test('a run with no recorded step is incomplete and progress is not shared between runs', async () => {
  const { step, report } = mod()
  await step('a1', 0, [])
  await step(undefined, 0, [])
  expect(await report(REVIEWER, 'VERDICT: APPROVE')).toBe('VERDICT: APPROVE')
  expect(await report(REVIEWER, 'VERDICT: APPROVE')).toMatch(/^INCOMPLETE:/)
  expect(await report(REVIEWER, 'VERDICT: APPROVE', 'a2')).toMatch(/^INCOMPLETE:/)
})

test('a report of another agent is never rewritten', async () => {
  const { report } = mod()
  expect(await report('general-purpose', 'partial', 'a1', 'failed')).toBe('partial')
})
