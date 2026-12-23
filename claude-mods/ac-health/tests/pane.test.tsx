import type { On } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'

// The engine reads a path as the host does: a drive path such as C:/ac is absolute only on Windows, and on Linux it resolves
// under the working folder and never matches the mocked files, while a rooted path gets the current drive on Windows. The
// sandbox has no `process`, so the host shows in this file's own folder: a drive path on Windows, a rooted one elsewhere.
const onWindows = /^[A-Za-z]:/.test((import.meta as { dir?: string }).dir ?? '')
const ROOT = onWindows ? 'C:/ac/.claude/worktrees/wt' : '/ac/.claude/worktrees/wt'

const PANE = {
  plugin: 'ac-health',
  component: 'Pane',
  requestId: 'ac-health',
  props: {
    title: 'Agent Context health',
    isFocused: false,
    bodyColumns: 100,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 40 },
    view: {},
  },
} as const

const REPORT = {
  schemaVersion: 1,
  generatedAt: '2026-10-29T20:00:00Z',
  repository: 'wbl-org/agent-context',
  status: 'error',
  sections: {
    skillSync: { status: 'warn', summary: 'no skill-sync report' },
    actions: { status: 'error', summary: 'jobs are not starting (5 of the last 5 runs)', refusalReason: 'recent account payments have failed' },
    release: { status: 'warn', summary: 'main is 518 commits ahead of release v5.27.1' },
    leases: { status: 'unknown', summary: 'check failed: TimeoutExpired', problems: ['session_lease.py timed out after 300 seconds'] },
    instructionBudget: { status: 'ok', summary: 'largest bundle 100093 of 150000 bytes (67%)' },
    gates: { status: 'ok', summary: 'no gate or check running', processes: [] },
    fullChecks: { status: 'error', summary: 'full check failed at 45423992d2a2 6 days ago: pytest', failed: ['pytest'], failure: null, log: 'C:/ac/full.log' },
    repositoryContexts: {
      status: 'warn',
      summary: '1 of 5 repository contexts out of date (4 errors, 0 warnings)',
      contexts: [{ context: '.agents/repository/main/context.md', repository: 'owner/main', errors: 4, warnings: 0, snapshotAgeDays: 38 }],
    },
    mods: {
      status: 'warn',
      summary: 'mods loaded as published: 4; not as published: 1',
      drift: [{ id: 'target-router@agent-context', state: 'stale', reason: 'version 0.1.1 installed', fixWith: 'claude plugin update target-router@agent-context' }],
    },
    followUps: { status: 'warn', summary: '1 open follow-ups', open: [{ ref: 'r1#note', summary: 'Apply the note' }] },
  },
}

type Run = { argv: readonly string[]; cwd?: string }

type Output = { exitCode: number; stdout: string; stderr: string } | { deny: string } | 'pending'

const HOME = onWindows ? 'C:/home' : '/home'
const SETUP_STATE = JSON.stringify({ repositoryPath: ROOT })

const host = (on: On, outputs: Output[], files: string[] = [`${ROOT}/scripts/agent_context_health.py`], cwdRefusals = 0, isRecorded = true) => {
  const runs: Run[] = []
  const opened: string[] = []
  // The engine's clock settles the event loop itself; a fixed count of microtask turns can end before a slow runner's work does.
  const clock = mock.clock(on, { now: 1_000 })
  let refusals = cwdRefusals
  on('session.cwd', () => {
    if (refusals === 0) return { value: `${ROOT}/docs` }
    refusals -= 1
    return { deny: 'session folder unavailable' }
  })
  on('env.get', () => ({ value: isRecorded ? HOME : undefined }))
  on('fs.stat', (_, e) =>
    files.includes(e.path.replace(/\\/g, '/')) ? { value: { kind: 'file', size: 1, mtimeMs: 0, isLink: false } } : { deny: 'ENOENT' },
  )
  on('fs.read', (_, e) => (isRecorded && e.path.replace(/\\/g, '/') === `${HOME}/.agents/agent-context.setup-state.json` ? { value: SETUP_STATE } : { deny: 'ENOENT' }))
  on('ui.open', (_, e) => {
    opened.push(e.id)
    return { value: { isPlaced: true } } as never
  })
  on('process.run', (_, e) => {
    runs.push({ argv: e.argv, cwd: e.init?.cwd })
    const output = outputs[Math.min(runs.length - 1, outputs.length - 1)]!
    if (output === 'pending') return new Promise<never>(() => undefined)
    if ('deny' in output) return { deny: output.deny }
    return { value: { ...output, isStdoutTruncated: false, isStderrTruncated: false } } as never
  })
  return { runs, opened, settle: clock.settle }
}

const storedView = (on: On, value: unknown) => {
  let entry: { value: unknown; version: number } = { value: { shape: 'view-2', value }, version: 1 }
  on('state.get', (_, e, next) => (e.plugin === 'ac-health' && e.key === 'view' ? ({ value: entry } as never) : next(e)))
  on('state.set', (_, e, next) => {
    if (e.plugin !== 'ac-health' || e.key !== 'view') return next(e)
    if (e.ifVersion !== undefined && e.ifVersion !== entry.version) return { value: { isSet: false, version: entry.version } } as never
    entry = { value: e.value, version: entry.version + 1 }
    return { value: { isSet: true, version: entry.version } } as never
  })
}

const text = (pattern: string | RegExp) => ({ type: 'Text', text: pattern }) as const

test('the command opens the pane and runs the script in the checkout', async ($, on) => {
  const { runs, opened, settle } = host(on, [{ exitCode: 0, stdout: JSON.stringify(REPORT), stderr: '' }])
  const ran = await $.command.run({ command: 'ac-health', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  await settle()
  expect(opened).toEqual(['ac-health'])
  expect(String((ran as { text?: string }).text)).toBe('Agent Context health pane opened; the check can take up to 5 minutes.')
  expect(runs[0]?.argv).toEqual(['python', `${ROOT}/scripts/agent_context_health.py`, '--json'])
  expect(runs[0]?.cwd).toBe(ROOT)
})

for (const surface of ['terminal', 'desktop', 'vscode', 'mobile'] as const) {
  test(`the ${surface} pane draws every section of the report`, async ($, on) => {
    const { settle } = host(on, [{ exitCode: 0, stdout: JSON.stringify(REPORT), stderr: '' }])
    await $.command.run({ command: 'ac-health', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
    await settle()
    const ui = await $.ui.mount({ ...PANE, surface })
    expect(await ui.find(text(/✗ error/))).toBeDefined()
    expect(await ui.find(text('GitHub Actions'))).toBeDefined()
    expect(await ui.find(text(/jobs are not starting/))).toBeDefined()
    expect(await ui.find(text(/recent account payments have failed/))).toBeDefined()
    expect(await ui.find(text(/518 commits ahead/))).toBeDefined()
    expect(await ui.find(text('Full checks'))).toBeDefined()
    expect(await ui.find(text(/failed: pytest/))).toBeDefined()
    expect(await ui.find(text(/log: C:\/ac\/full\.log/))).toBeDefined()
    expect(await ui.find(text('Repository contexts'))).toBeDefined()
    expect(await ui.find(text(/owner\/main: 4 errors, 0 warnings \(snapshot 38 days old\)/))).toBeDefined()
    expect(await ui.find(text(/r1#note: Apply the note/))).toBeDefined()
    expect((await ui.find(text(/claude plugin update target-router@agent-context/)))?.props.wrap).toBe('wrap')
    expect((await ui.find(text(/timed out after 300 seconds/)))?.props.wrap).toBe('wrap')
    await ui.unmount()
  })
}

test('a running check says how long it can take', async ($, on) => {
  const { settle } = host(on, ['pending'])
  await $.command.run({ command: 'ac-health', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  await settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find(text(/Running the health checks; this can take up to 5 minutes/))).toBeDefined()
  await ui.unmount()
})

test('a script that gives no report shows why, and refresh runs it again', async ($, on) => {
  const { runs, settle } = host(on, [
    { exitCode: 1, stdout: '', stderr: 'Traceback\nModuleNotFoundError: github_api\n' },
    { exitCode: 0, stdout: JSON.stringify(REPORT), stderr: '' },
  ])
  await $.command.run({ command: 'ac-health', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  await settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find(text(/gave no report \(exit 1\): ModuleNotFoundError: github_api/))).toBeDefined()
  await ui.press({ key: 'refresh' })
  await settle()
  expect(runs.length).toBe(2)
  expect(await ui.find(text('Follow-ups'))).toBeDefined()
  expect(await ui.find(text(/gave no report/))).toBeUndefined()
  await ui.unmount()
})

test('a check that fails before the script runs shows why, and refresh runs it', async ($, on) => {
  const { runs, settle } = host(on, [{ exitCode: 0, stdout: JSON.stringify(REPORT), stderr: '' }], undefined, 1)
  await $.command.run({ command: 'ac-health', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  await settle()
  expect(runs.length).toBe(0)
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find(text(/session folder unavailable/))).toBeDefined()
  await ui.press({ key: 'refresh' })
  await settle()
  expect(runs.length).toBe(1)
  expect(await ui.find(text('Follow-ups'))).toBeDefined()
  await ui.unmount()
})

test('a check an earlier instance left running reads as interrupted', async ($, on) => {
  host(on, [])
  storedView(on, { phase: 'loading', report: null, error: null, root: ROOT, startedAt: 900 })
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start({ cwd: ROOT, surface: null, isInteractive: true })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find(text(/interrupted/))).toBeDefined()
  await ui.unmount()
})

test('refresh runs a check that an earlier instance left running', async ($, on) => {
  const { runs, settle } = host(on, [{ exitCode: 0, stdout: JSON.stringify(REPORT), stderr: '' }])
  storedView(on, { phase: 'loading', report: null, error: null, root: ROOT, startedAt: 900 })
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start({ cwd: ROOT, surface: null, isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'refresh' })
  await settle()
  expect(runs.length).toBe(1)
  await ui.unmount()
  ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find(text('Follow-ups'))).toBeDefined()
  expect(await ui.find(text(/interrupted/))).toBeUndefined()
  await ui.unmount()
})

test('a stored loading view without a start time lets a press run a check', async ($, on) => {
  const { runs, settle } = host(on, [{ exitCode: 0, stdout: JSON.stringify(REPORT), stderr: '' }])
  storedView(on, { phase: 'loading', report: null, error: null, root: ROOT, startedAt: null })
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start({ cwd: ROOT, surface: null, isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'refresh' })
  await settle()
  expect(runs.length).toBe(1)
  await ui.unmount()
  ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find(text('Follow-ups'))).toBeDefined()
  await ui.unmount()
})

test('two commands at once run the script once', async ($, on) => {
  const { runs, settle } = host(on, [{ exitCode: 0, stdout: JSON.stringify(REPORT), stderr: '' }])
  const run = { command: 'ac-health', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } } as const
  await Promise.all([$.command.run(run), $.command.run(run)])
  await settle()
  expect(runs.length).toBe(1)
})

test('a session start while this instance checks leaves its check running', async ($, on) => {
  const { runs, settle } = host(on, ['pending'])
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.command.run({ command: 'ac-health', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  await settle()
  expect(runs.length).toBe(1)
  await $.session.start({ cwd: ROOT, surface: null, isInteractive: true })
  await settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find(text(/interrupted/))).toBeUndefined()
  expect(await ui.find(text(/Running the health checks/))).toBeDefined()
  await ui.unmount()
})

test('a script run that is cut off shows why, and refresh runs it again', async ($, on) => {
  const { runs, settle } = host(on, [{ deny: 'timed out after 300000 ms' }, { exitCode: 0, stdout: JSON.stringify(REPORT), stderr: '' }])
  await $.command.run({ command: 'ac-health', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  await settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find(text(/could not run: .*timed out after 300000 ms/))).toBeDefined()
  await ui.press({ key: 'refresh' })
  await settle()
  expect(runs.length).toBe(2)
  expect(await ui.find(text('Follow-ups'))).toBeDefined()
  await ui.unmount()
})

test('without an Agent Context checkout nothing runs and the pane says so', async ($, on) => {
  const { runs, settle } = host(on, [{ exitCode: 0, stdout: '', stderr: '' }], [])
  await $.command.run({ command: 'ac-health', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  await settle()
  expect(runs.length).toBe(0)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find(text(/No Agent Context checkout holding scripts\/agent_context_health\.py was found/))).toBeDefined()
  await ui.unmount()
})

test('without a recorded checkout a clone above the session never runs', async ($, on) => {
  const { runs, settle } = host(on, [{ exitCode: 0, stdout: JSON.stringify(REPORT), stderr: '' }], undefined, 0, false)
  await $.command.run({ command: 'ac-health', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  await settle()
  expect(runs.length).toBe(0)
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find(text(/No Agent Context checkout holding scripts\/agent_context_health\.py was found/))).toBeDefined()
  await ui.unmount()
})

test('the command is registered at session start', async ($, on) => {
  const registered: string[] = []
  on('command.register', (_, e) => {
    registered.push(e.name)
    return { value: { command: e.name } }
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start({ cwd: ROOT, surface: null, isInteractive: true })
  expect(registered).toEqual(['ac-health'])
})

const heldChecks = (on: On) => {
  const runs: Run[] = []
  const pending: ((value: { exitCode: number; stdout: string; stderr: string }) => void)[] = []
  const clock = mock.clock(on, { now: 1_000 })
  on('session.cwd', () => ({ value: `${ROOT}/docs` }))
  on('env.get', () => ({ value: HOME }))
  on('fs.stat', (_, e) =>
    e.path.replace(/\\/g, '/') === `${ROOT}/scripts/agent_context_health.py` ? { value: { kind: 'file', size: 1, mtimeMs: 0, isLink: false } } : { deny: 'ENOENT' },
  )
  on('fs.read', (_, e) => (e.path.replace(/\\/g, '/') === `${HOME}/.agents/agent-context.setup-state.json` ? { value: SETUP_STATE } : { deny: 'ENOENT' }))
  on('ui.open', () => ({ value: { isPlaced: true } }) as never)
  on('process.run', async (_, e) => {
    runs.push({ argv: e.argv, cwd: e.init?.cwd })
    const output = await new Promise<{ exitCode: number; stdout: string; stderr: string }>(resolve => pending.push(resolve))
    return { value: { ...output, isStdoutTruncated: false, isStderrTruncated: false } } as never
  })
  return { runs, pending, clock }
}

test('a press while a check runs is ignored before the timeout', async ($, on) => {
  const { runs, clock } = heldChecks(on)
  await $.command.run({ command: 'ac-health', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find(text(/Running the health checks/))).toBeDefined()
  await clock.set(1_000 + 299_999)
  await ui.press({ key: 'refresh' })
  await clock.settle()
  expect(runs.length).toBe(1)
  await ui.unmount()
})

test('a press once a check has run for the timeout starts another', async ($, on) => {
  const { runs, pending, clock } = heldChecks(on)
  await $.command.run({ command: 'ac-health', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  await clock.settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await clock.set(1_000 + 300_000)
  await ui.press({ key: 'refresh' })
  await clock.settle()
  expect(runs.length).toBe(2)
  for (const resolve of pending) resolve({ exitCode: 0, stdout: JSON.stringify(REPORT), stderr: '' })
  await clock.settle()
  expect(await ui.find(text('Follow-ups'))).toBeDefined()
  await ui.unmount()
})
