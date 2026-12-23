import { describe, expect, test } from 'claude-code/testing'

import { detailLines, failureText, findCheckout, joinPath, normalizePath, orderedSections, parentOf, parseReport } from '../hooks/model'

const REPORT = {
  schemaVersion: 1,
  generatedAt: '2026-10-29T20:00:00Z',
  repository: 'wbl-org/agent-context',
  status: 'error',
  sections: {
    followUps: { status: 'warn', summary: '2 open follow-ups', open: [{ ref: 'r1#a', summary: 'Apply A' }, { ref: 'r2#b', summary: 'Apply B' }] },
    repositoryContexts: { status: 'warn', summary: '1 of 2 repository contexts out of date (1 errors, 0 warnings)' },
    extra: { status: 'ok', summary: 'later section' },
    fullChecks: { status: 'ok', summary: 'full check passed' },
    actions: { status: 'error', summary: 'jobs are not starting', refusalReason: 'Billing' },
    skillSync: { status: 'warn', summary: 'no report' },
  },
}

describe('paths', () => {
  test('normalizes and walks Windows and POSIX paths', () => {
    expect(normalizePath('C:\\src\\repo\\')).toBe('C:/src/repo')
    expect(normalizePath('C:\\')).toBe('C:/')
    expect(parentOf('C:/src/repo')).toBe('C:/src')
    expect(parentOf('C:/src')).toBe('C:/')
    expect(parentOf('C:/')).toBe(null)
    expect(parentOf('/home/me')).toBe('/home')
    expect(parentOf('/home')).toBe(null)
    expect(joinPath('C:/', 'scripts/x.py')).toBe('C:/scripts/x.py')
  })
})

describe('findCheckout', () => {
  const existing = (paths: string[]) => async (path: string) => paths.includes(path)
  const reading = (files: Record<string, string>) => async (path: string) => {
    const text = files[path]
    if (text === undefined) throw new Error('ENOENT')
    return text
  }
  const RECORDED = JSON.stringify({ repositoryPath: 'C:\\ac' })

  test('runs the recorded checkout rather than an unrelated clone above the session', async () => {
    const exists = existing(['C:/old/scripts/agent_context_health.py', 'C:/ac/scripts/agent_context_health.py'])
    const read = reading({ 'C:/old/.git': 'gitdir: C:/elsewhere/.git/worktrees/old\n' })
    expect(await findCheckout(exists, read, 'C:/old/app/src', RECORDED)).toBe('C:/ac')
    expect(await findCheckout(exists, reading({}), 'C:/old/app/src', RECORDED)).toBe('C:/ac')
  })

  test('runs a worktree of the recorded checkout from its own folder', async () => {
    const exists = existing([
      'C:/ac/.claude/worktrees/wt/scripts/agent_context_health.py',
      'C:/ac-wt/x/scripts/agent_context_health.py',
      'C:/ac/scripts/agent_context_health.py',
    ])
    const read = reading({
      'C:/ac/.claude/worktrees/wt/.git': 'gitdir: C:/ac/.git/worktrees/wt\n',
      'C:/ac/.git/worktrees/wt/gitdir': 'C:/ac/.claude/worktrees/wt/.git\n',
      'C:/ac-wt/x/.git': 'gitdir: c:\\AC\\.git\\worktrees\\x\r\n',
      'c:/AC/.git/worktrees/x/gitdir': 'C:/ac-wt/x/.git\r\n',
    })
    expect(await findCheckout(exists, read, 'C:/ac/.claude/worktrees/wt/docs', RECORDED)).toBe('C:/ac/.claude/worktrees/wt')
    expect(await findCheckout(exists, read, 'C:/ac-wt/x/docs', RECORDED)).toBe('C:/ac-wt/x')
  })

  test('runs the recorded checkout when a worktree pointer has no matching entry', async () => {
    const exists = existing(['C:/fake/scripts/agent_context_health.py', 'C:/ac/scripts/agent_context_health.py'])
    const orphan = reading({ 'C:/fake/.git': 'gitdir: C:/ac/.git/worktrees/wt\n' })
    const other = reading({ 'C:/fake/.git': 'gitdir: C:/ac/.git/worktrees/wt\n', 'C:/ac/.git/worktrees/wt/gitdir': 'C:/ac-wt/wt/.git\n' })
    expect(await findCheckout(exists, orphan, 'C:/fake/docs', RECORDED)).toBe('C:/ac')
    expect(await findCheckout(exists, other, 'C:/fake/docs', RECORDED)).toBe('C:/ac')
  })

  test('runs the recorded checkout from a session inside it', async () => {
    const exists = existing(['C:/ac/scripts/agent_context_health.py'])
    expect(await findCheckout(exists, reading({}), 'C:/ac/docs', RECORDED)).toBe('C:/ac')
    expect(await findCheckout(exists, reading({}), 'C:/other/app', RECORDED)).toBe('C:/ac')
  })

  test('runs nothing without a usable record, even from a folder holding the script', async () => {
    const exists = existing(['C:/ac/.claude/worktrees/wt/scripts/agent_context_health.py', 'C:/ac/scripts/agent_context_health.py'])
    expect(await findCheckout(exists, reading({}), 'C:/ac/.claude/worktrees/wt/docs', null)).toBe(null)
    expect(await findCheckout(exists, reading({}), 'C:/ac/.claude/worktrees/wt/docs', '{')).toBe(null)
    expect(await findCheckout(exists, reading({}), 'C:/ac/.claude/worktrees/wt/docs', JSON.stringify({ repositoryPath: 'C:\\gone' }))).toBe(null)
  })

  test('finds nothing without the script', async () => {
    expect(await findCheckout(existing([]), reading({}), 'C:/other/app', RECORDED)).toBe(null)
    expect(await findCheckout(existing([]), reading({}), 'C:/other/app', '{')).toBe(null)
    expect(await findCheckout(existing([]), reading({}), '/srv/app', null)).toBe(null)
  })
})

describe('parseReport', () => {
  test('accepts the script output and orders the known sections first', () => {
    const report = parseReport(JSON.stringify(REPORT))
    expect(report?.status).toBe('error')
    expect(orderedSections(report!).map(item => item.title)).toEqual([
      'Skill sync',
      'GitHub Actions',
      'Full checks',
      'Repository contexts',
      'Follow-ups',
      'extra',
    ])
  })

  test('refuses output that is not a health report', () => {
    expect(parseReport('Traceback (most recent call last)')).toBe(null)
    expect(parseReport('null')).toBe(null)
    expect(parseReport(JSON.stringify({ ...REPORT, status: 'fine' }))).toBe(null)
    expect(parseReport(JSON.stringify({ ...REPORT, sections: { a: { status: 'ok' } } }))).toBe(null)
  })
})

describe('detailLines', () => {
  test('names what to look at in each section', () => {
    expect(detailLines('actions', { status: 'error', summary: '', refusalReason: 'Billing' })).toEqual(['Billing'])
    expect(detailLines('skillSync', { status: 'error', summary: '', errors: ['fetch failed', 3] })).toEqual(['fetch failed'])
    expect(detailLines('gates', { status: 'warn', summary: '', processes: [{ pid: 4, script: 'run_checks.py' }] })).toEqual(['4 run_checks.py'])
    expect(detailLines('instructionBudget', { status: 'ok', summary: '', largest: 'mutation / Task' })).toEqual(['largest: mutation / Task'])
    expect(detailLines('release', { status: 'warn', summary: '' })).toEqual([])
  })

  test('names what a full check in error left and each out-of-date repository context', () => {
    const log = 'C:/ac/.git/agent-context-checks/full.log'
    expect(detailLines('fullChecks', { status: 'error', summary: '', failed: ['pytest', 'authoring'], failure: null, log })).toEqual([
      'failed: pytest, authoring',
      `log: ${log}`,
    ])
    expect(detailLines('fullChecks', { status: 'error', summary: '', failed: [], problems: ['git fetch failed'], log })).toEqual(['git fetch failed', `log: ${log}`])
    expect(detailLines('fullChecks', { status: 'warn', summary: '', failed: [], failure: null, log })).toEqual([])
    const contexts = [
      { repository: 'owner/a', errors: 4, warnings: 2, snapshotAgeDays: 38 },
      { repository: 'owner/b', errors: 0, warnings: 0, snapshotAgeDays: 3 },
      { repository: 'owner/c', errors: 0, warnings: 1 },
    ]
    expect(detailLines('repositoryContexts', { status: 'warn', summary: '', contexts })).toEqual([
      'owner/a: 4 errors, 2 warnings (snapshot 38 days old)',
      'owner/c: 0 errors, 1 warnings',
    ])
  })

  test('lists the shell-guard rules in the order the script sorted them', () => {
    const rules = [
      { entry: 'stderr-merged-into-json-output.md', count: 12 },
      { entry: 'windows-python3-store-alias.md', count: 2 },
    ]
    expect(detailLines('shellGuard', { status: 'ok', summary: '', rules })).toEqual(['12× stderr-merged-into-json-output.md', '2× windows-python3-store-alias.md'])
    expect(detailLines('shellGuard', { status: 'ok', summary: '' })).toEqual([])
  })

  test('lists the delivery scorecard skills with their runs and deliveries', () => {
    const bySkill = [
      { key: 'bug-fixer', runs: 12, deliveries: 9 },
      { key: 'skill-updater', runs: 3, deliveries: 0 },
    ]
    expect(detailLines('deliveryScorecard', { status: 'ok', summary: '', bySkill })).toEqual(['bug-fixer: 12 runs, 9 deliveries', 'skill-updater: 3 runs, 0 deliveries'])
    expect(detailLines('deliveryScorecard', { status: 'unknown', summary: '' })).toEqual([])
  })

  test('lists each live session lease with its holder and note', () => {
    const leases = [
      { kind: 'branch', name: 'o/r:feature', session: 'session-a', note: 'deliver' },
      { kind: 'docker', name: 'stack', session: 'session-b', note: '' },
    ]
    expect(detailLines('leases', { status: 'ok', summary: '', leases })).toEqual(['branch o/r:feature: session-a (deliver)', 'docker stack: session-b'])
    expect(detailLines('leases', { status: 'ok', summary: '' })).toEqual([])
  })

  test('lists each mod that is not as published with its fix', () => {
    const drift = [
      { id: 'target-router@agent-context', state: 'stale', reason: 'version 0.1.1 installed, the checkout holds 0.1.3', fixWith: 'claude plugin update target-router' },
      { id: 'bounded-roles@agent-context', state: 'not installed', reason: null, fixWith: 'claude plugin install bounded-roles' },
    ]
    expect(detailLines('mods', { status: 'warn', summary: '', drift })).toEqual([
      'target-router@agent-context stale (version 0.1.1 installed, the checkout holds 0.1.3): claude plugin update target-router',
      'bounded-roles@agent-context not installed: claude plugin install bounded-roles',
    ])
    expect(detailLines('mods', { status: 'ok', summary: '' })).toEqual([])
    expect(detailLines('mods', { status: 'warn', summary: '', drift: [], problems: ['marketplace points to X'] })).toEqual(['marketplace points to X'])
    expect(detailLines('release', { status: 'unknown', summary: '', problems: ['timed out'] })).toEqual(['timed out'])
    expect(detailLines('mods', { status: 'warn', summary: '', drift: [...drift, ...drift, ...drift] })).toHaveLength(6)
  })

  test('caps long lists and counts the rest', () => {
    const open = Array.from({ length: 8 }, (_, index) => ({ ref: `r#${index}`, summary: 's' }))
    const lines = detailLines('followUps', { status: 'warn', summary: '', open })
    expect(lines.length).toBe(5)
    expect(lines[4]).toBe('… and 4 more')
  })
})

test('failure text keeps the last error line', () => {
  expect(failureText(2, 'Traceback\nValueError: bad\n')).toBe('The health script gave no report (exit 2): ValueError: bad')
  expect(failureText(1, '')).toBe('The health script gave no report (exit 1)')
})
