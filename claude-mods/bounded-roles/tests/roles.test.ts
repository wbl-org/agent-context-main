import { expect, test } from 'claude-code/testing'

import { incomplete, refusal, remoteRefusal, ROLES, roleOf, unfinished } from '../hooks/roles'

const MOD = { plugin: 'bounded-roles@agent-context' }
const reviewer = ROLES[0]!

test('each role is limited in tools and turns, and only the tester has a shell', () => {
  expect(ROLES.map(role => [role.name, role.tools.join(' '), role.maxTurns])).toEqual([
    ['reviewer', 'Read Glob Grep', 50],
    ['tester', 'Read Glob Grep Bash', 30],
  ])
})

test('the mod starts its own roles, installed or loaded from a folder', () => {
  for (const role of ROLES) {
    for (const plugin of ['bounded-roles@agent-context', 'bounded-roles@inline']) {
      expect(refusal({ subagentType: `bounded-roles:${role.name}`, provider: { plugin } })).toBeUndefined()
    }
  }
})

test('a definition of the same name from anywhere else is refused with its provider', () => {
  for (const plugin of ['flag', 'engine', 'other@agent-context', 'bounded-roles@elsewhere']) {
    expect(refusal({ subagentType: 'bounded-roles:reviewer', provider: { plugin } })).toContain(`"${plugin}" provides`)
  }
})

test('the file roles are refused with the bound type to use', () => {
  expect(refusal({ subagentType: 'ac-reviewer', provider: { plugin: 'engine' } })).toContain('"bounded-roles:reviewer"')
  expect(refusal({ subagentType: 'ac-tester', provider: { plugin: 'engine' } })).toContain('"bounded-roles:tester"')
})

test('a resumed or teammate role is refused', () => {
  const spawn = { subagentType: 'bounded-roles:tester', provider: MOD }
  expect(refusal({ ...spawn, resume: { agentId: 'a1' } })).toContain('new 30-turn limit')
  expect(refusal({ ...spawn, isTeammate: true })).toContain('teammate')
})

test('a role whose report the engine never raises is refused', () => {
  expect(refusal({ subagentType: 'bounded-roles:reviewer', provider: MOD, workflow: { runId: 'wf_1', agentIndex: 1 } })).toContain('in a workflow')
  expect(remoteRefusal('bounded-roles:reviewer', 'remote')).toContain('remote run')
  expect(remoteRefusal('bounded-roles:reviewer', 'worktree')).toBeUndefined()
  expect(remoteRefusal('bounded-roles:reviewer', undefined)).toBeUndefined()
  expect(remoteRefusal('general-purpose', 'remote')).toBeUndefined()
  expect(remoteRefusal(undefined, 'remote')).toBeUndefined()
})

test('any other agent is left alone, resumed or not', () => {
  for (const subagentType of ['general-purpose', 'Explore', 'toString', 'other:reviewer']) {
    expect(refusal({ subagentType, provider: { plugin: 'engine' }, resume: { agentId: 'a1' } })).toBeUndefined()
    expect(roleOf(subagentType)).toBeUndefined()
  }
})

test('a finished run has no cause to report', () => {
  expect(unfinished(reviewer, 'completed', { steps: 3, calling: false }, 'VERDICT: APPROVE')).toBeUndefined()
  expect(unfinished(reviewer, 'completed', { steps: 20, calling: false }, 'VERDICT: APPROVE')).toBeUndefined()
})

test('a run that stopped early names its cause, even when it wrote a verdict', () => {
  const text = 'VERDICT: APPROVE'
  expect(unfinished(reviewer, 'completed', { steps: 50, calling: true }, text)).toBe('stopped at its 50-turn limit')
  expect(unfinished(reviewer, 'completed', { steps: 4, calling: true }, text)).toContain('still calling tools')
  expect(unfinished(reviewer, 'failed', { steps: 4, calling: false }, text)).toBe('run failed')
  expect(unfinished(reviewer, 'completed', undefined, text)).toContain('no step')
  expect(unfinished(reviewer, 'completed', { steps: 4, calling: false }, ' \n')).toContain('without a report')
})

test('an incomplete report never starts with a verdict line and keeps the partial output', () => {
  const report = incomplete(reviewer, 'stopped at its 50-turn limit', 'VERDICT: APPROVE\nfine')
  expect(report.split('\n')[0]).toMatch(/^INCOMPLETE: the reviewer stopped at its 50-turn limit\./)
  expect(report).toContain('Partial output:\nVERDICT: APPROVE\nfine')
  expect(incomplete(reviewer, 'run failed', '')).not.toContain('Partial output')
})
