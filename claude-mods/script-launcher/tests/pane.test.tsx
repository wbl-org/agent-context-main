import type { On } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'

const TERMINAL = 'mcp__terminal__run_in_terminal'
const LIST = 'mcp__terminal__list_terminal_tabs'
const STOP = 'mcp__terminal__stop_terminal_tab'
const SHOW = 'mcp__ccd_view__show_pane'
const ROOT = 'C:/src/app/.claude/worktrees/wt'

const PANE = {
  plugin: 'script-launcher',
  component: 'Pane',
  requestId: 'script-launcher',
  props: {
    title: 'Scripts',
    isFocused: false,
    bodyColumns: 80,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 40 },
    view: {},
  },
} as const

const BAND = {
  plugin: 'script-launcher',
  component: 'AbovePrompt',
  props: { hasSurvey: false, isWorking: false, maxRows: 10, bodyColumns: 80, scroll: { offset: 0, bodyRows: 9 } },
} as const

const CATALOG = {
  repository: 'acme/app',
  scripts: [
    { name: 'env', command: 'pwsh ./setup/env.ps1', kind: 'required', description: 'Sets the user variables' },
    { name: 'dev', command: 'npm run dev', kind: 'server', description: 'Dev servers of this worktree' },
    { name: 'deploy', command: 'npm run deploy', cwd: 'web', kind: 'task', description: 'Deploys the app', confirm: true },
    { name: 'api', command: 'npm run api-old', kind: 'server' },
  ],
  discovered: { hide: ['scripts/publish_*.py'], confirm: ['scripts/upstream.py'] },
}

const FILES: Record<string, string> = {
  [`${ROOT}/.git`]: 'gitdir: C:/src/app/.git/worktrees/wt\n',
  'C:/src/app/.git/worktrees/wt/commondir': '../..\n',
  'C:/src/app/.git/config': '[remote "origin"]\n\turl = https://github.com/Acme/App.git\n',
  [`${ROOT}/package.json`]: JSON.stringify({ scripts: { dev: 'vite', lint: 'eslint .', 'db:reset': 'node reset.js' } }),
  [`${ROOT}/.claude/scripts.json`]: JSON.stringify({ scripts: [{ name: 'api', command: 'npm run api', kind: 'server' }] }),
  [`${ROOT}/scripts/tool.py`]: 'import sys\n\nif __name__ == "__main__":\n    sys.exit(0)\n',
  [`${ROOT}/scripts/helper.py`]: 'VALUE = 1\n',
  [`${ROOT}/scripts/test_tool.py`]: 'if __name__ == "__main__":\n    pass\n',
  [`${ROOT}/scripts/publish_site.py`]: 'if __name__ == "__main__":\n    pass\n',
  [`${ROOT}/scripts/upstream.py`]: 'if __name__ == "__main__":\n    pass\n',
}

const entry = (name: string, kind: 'file' | 'dir' = 'file', isLink = false) => ({ name, kind, size: 10, mtimeMs: 0, isLink })

const LISTS: Record<string, ReturnType<typeof entry>[]> = {
  [ROOT]: [entry('deploy-dev.cmd')],
  [`${ROOT}/scripts`]: [entry('tool.py'), entry('helper.py'), entry('test_tool.py'), entry('publish_site.py'), entry('upstream.py')],
  [`${ROOT}/setup`]: [entry('install-tools.ps1'), entry('local', 'dir'), entry('linked', 'dir', true)],
  [`${ROOT}/setup/local`]: [entry('go.ps1'), entry('notes.md')],
  [`${ROOT}/setup/linked`]: [entry('loop.ps1')],
}

const mockedPath = (path: string): string => {
  const forward = path.replace(/\\/g, '/')
  const drive = forward.indexOf('C:/')
  return drive < 0 ? forward : forward.slice(drive)
}

type Called = { tool: string; input: Record<string, unknown> }

const host = (on: On, tools: string[] = [TERMINAL, LIST, STOP]) => {
  const called: Called[] = []
  const toasts: string[] = []
  const copied: string[] = []
  const opened: string[] = []
  const running: Record<string, boolean> = {}
  let next = 1
  mock.clock(on, { now: Date.parse('2026-10-14T12:00:00Z') })
  mock.store(on, {})
  on('session.cwd', () => ({ value: `${ROOT}/web` }))
  on('fs.read', (_, e) => {
    const path = mockedPath(e.path)
    if (path.endsWith('/catalog/acme__app.json')) return { value: JSON.stringify(CATALOG) }
    return path in FILES ? { value: FILES[path]! } : { deny: 'ENOENT' }
  })
  on('fs.stat', (_, e) =>
    mockedPath(e.path) === `${ROOT}/.git` ? { value: { kind: 'file', size: 40, mtimeMs: 0, isLink: false } } : { deny: 'ENOENT' },
  )
  on('fs.list', (_, e) => {
    const path = mockedPath(e.path)
    return path in LISTS ? { value: LISTS[path]! } : { deny: 'ENOENT' }
  })
  on('ui.open', (_, e) => {
    opened.push(e.id)
    return { value: { isPlaced: true } } as never
  })
  on('ui.toast', (_, e) => {
    toasts.push(e.text)
    return { value: undefined } as never
  })
  on('ui.copy', (_, e) => {
    copied.push(e.text)
    return { value: undefined } as never
  })
  on('tool.list', () => ({ value: tools.map(name => ({ name, description: '', mcp: true })) }))
  on('tool.check', () => ({ decision: 'allow' }))
  on('tool.call', (_, e) => {
    const { tool, ...input } = e as unknown as { tool: string } & Record<string, unknown>
    called.push({ tool, input })
    if (tool === TERMINAL) {
      const tabId = `c${next++}`
      running[tabId] = true
      return { result: '', text: `{"tab_id":"${tabId}","cwd":"${String(input.cwd).replace(/\\/g, '\\\\')}"}\nTyped the command.` }
    }
    if (tool === LIST) {
      return { result: '', text: JSON.stringify(Object.entries(running).map(([tab_id, is]) => ({ tab_id, title: 't', is_running_command: is }))) }
    }
    if (tool === STOP) {
      if (input.close === true) delete running[String(input.tab_id)]
      else running[String(input.tab_id)] = false
      return { result: '', text: 'idle' }
    }
    return { result: '', text: '' }
  })
  return { called, toasts, copied, opened, running }
}

const text = (value: string | RegExp) => ({ type: 'Text', text: value })

const launches = (called: Called[]) => called.filter(one => one.tool === TERMINAL)

test('/run lists the merged scripts and opens the pane', async ($, on) => {
  const { opened } = host(on)
  const ran = await $.command.run({ command: 'run', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  expect(ran.text).toContain('Scripts of acme/app in C:\\src\\app\\.claude\\worktrees\\wt:')
  expect(ran.text).toContain('- `api`: `npm run api` (asks confirmation, from .claude/scripts.json)')
  expect(ran.text).toContain('- `deploy`: `npm run deploy` — Deploys the app (in web, asks confirmation)')
  expect(ran.text).toContain('`db:reset`')
  expect(ran.text).not.toContain('- `dev`: `npm run dev` (')
  expect(ran.text).toContain('from the Scripts pane or with /run <name>')
  expect(ran.text).toContain('- `scripts/tool.py`: `python scripts/tool.py`')
  expect(ran.text).toContain('- `setup/install-tools.ps1`: `powershell -NoProfile -ExecutionPolicy Bypass -File .\\setup\\install-tools.ps1` (asks confirmation)')
  expect(ran.text).toContain('- `setup/local/go.ps1`: `powershell -NoProfile -ExecutionPolicy Bypass -File .\\setup\\local\\go.ps1`')
  expect(ran.text).not.toContain('helper.py')
  expect(ran.text).not.toContain('test_tool.py')
  expect(ran.text).not.toContain('loop.ps1')
  expect(ran.text).not.toContain('notes.md')
  expect(opened).toEqual(['script-launcher'])
})

for (const surface of ['terminal', 'desktop'] as const) {
  test(`the ${surface} pane groups the scripts and filters them`, async ($, on) => {
    host(on)
    await $.command.run({ command: 'run', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
    const ui = await $.ui.mount({ ...PANE, surface })
    expect(await ui.find(text('acme/app'))).toBeDefined()
    expect(await ui.find(text('Required setup'))).toBeDefined()
    expect(await ui.find({ key: 'run-env' })).toBeDefined()
    expect(await ui.find(text('Servers'))).toBeDefined()
    expect(await ui.find(text('Tasks'))).toBeDefined()
    expect(await ui.find({ key: 'run-dev' })).toBeDefined()
    expect(await ui.find({ key: 'run-api' })).toBeDefined()
    expect(await ui.find({ key: 'run-lint' })).toBeUndefined()
    expect(await ui.find({ key: 'filter' })).toBeDefined()
    await ui.input({ key: 'filter', text: 'deploy', kind: 'change' })
    expect(await ui.find({ key: 'run-deploy' })).toBeDefined()
    expect(await ui.find({ key: 'run-deploy-dev.cmd' })).toBeDefined()
    expect(await ui.find({ key: 'run-dev' })).toBeUndefined()
    expect(await ui.find({ key: 'run-env' })).toBeUndefined()
    expect(await ui.find(text('Servers'))).toBeUndefined()
    await ui.input({ key: 'filter', text: '', kind: 'change' })
    expect(await ui.find({ key: 'run-lint' })).toBeUndefined()
    await ui.unmount()
  })

  test(`the ${surface} pane shows and filters the discovered scripts`, async ($, on) => {
    host(on)
    await $.command.run({ command: 'run', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
    const ui = await $.ui.mount({ ...PANE, surface })
    await ui.press({ key: 'toggle-all' })
    expect(await ui.find({ key: 'run-lint' })).toBeDefined()
    expect(await ui.find({ key: 'run-deploy-dev.cmd' })).toBeDefined()
    await ui.input({ key: 'filter', text: 'reset', kind: 'change' })
    expect(await ui.find({ key: 'run-lint' })).toBeUndefined()
    expect(await ui.find({ key: 'run-db:reset' })).toBeDefined()
    await ui.unmount()
  })
}

test('a filter matching nothing says so once', async ($, on) => {
  host(on)
  await $.command.run({ command: 'run', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.input({ key: 'filter', text: 'zzz', kind: 'change' })
  expect(await ui.findAll(text('Nothing matches.'))).toHaveLength(1)
  await ui.input({ key: 'filter', text: 'deploy', kind: 'change' })
  expect(await ui.findAll(text('Nothing matches.'))).toHaveLength(0)
  await ui.input({ key: 'filter', text: 'env', kind: 'change' })
  expect(await ui.find({ key: 'run-env' })).toBeDefined()
  expect(await ui.findAll(text('Nothing matches.'))).toHaveLength(1)
  await ui.unmount()
})

test('a filter matching nothing says so once without discovered scripts', async ($, on) => {
  host(on)
  const saved = { pkg: FILES[`${ROOT}/package.json`]!, root: LISTS[ROOT]!, scripts: LISTS[`${ROOT}/scripts`]!, setup: LISTS[`${ROOT}/setup`]! }
  delete FILES[`${ROOT}/package.json`]
  delete LISTS[ROOT]
  delete LISTS[`${ROOT}/scripts`]
  delete LISTS[`${ROOT}/setup`]
  try {
    await $.command.run({ command: 'run', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
    const bare = await $.ui.mount({ ...PANE, surface: 'desktop' })
    expect(await bare.find({ key: 'toggle-all' })).toBeUndefined()
    await bare.input({ key: 'filter', text: 'zzz', kind: 'change' })
    expect(await bare.findAll(text('Nothing matches.'))).toHaveLength(1)
    await bare.input({ key: 'filter', text: '', kind: 'change' })
    expect(await bare.findAll(text('Nothing matches.'))).toHaveLength(0)
    await bare.unmount()
  } finally {
    FILES[`${ROOT}/package.json`] = saved.pkg
    LISTS[ROOT] = saved.root
    LISTS[`${ROOT}/scripts`] = saved.scripts
    LISTS[`${ROOT}/setup`] = saved.setup
  }
})

test('the catalog rules hide and confirm discovered scripts by name', async ($, on) => {
  const { called } = host(on)
  const ran = await $.command.run({ command: 'run', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  expect(ran.text).not.toContain('publish_site.py')
  expect(ran.text).toContain('- `scripts/upstream.py`: `python scripts/upstream.py` (asks confirmation)')
  expect(ran.text).toContain('- `scripts/tool.py`: `python scripts/tool.py` (asks confirmation)\n')
  expect(ran.text).not.toContain('## Catalog errors')

  const hidden = await $.command.run({
    command: 'run',
    args: 'scripts/publish_site.py',
    origin: { kind: 'composer' },
    presentation: { isFullscreen: true, columns: 120 },
  })
  expect(hidden.text).toContain('No script named “scripts/publish_site.py”')
  const waiting = await $.tool.call({ tool: 'mcp__script-launcher__run', name: 'scripts/upstream.py' } as never)
  expect(String(waiting.result)).toContain('must confirm it')
  expect(launches(called)).toHaveLength(0)
})

for (const surface of ['terminal', 'desktop'] as const) {
  test(`the catalog rules hide and confirm discovered scripts in the ${surface} pane`, async ($, on) => {
    const { called } = host(on)
    await $.command.run({ command: 'run', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
    const ui = await $.ui.mount({ ...PANE, surface })
    await ui.press({ key: 'toggle-all' })
    expect(await ui.find({ key: 'run-scripts/tool.py' })).toBeDefined()
    expect(await ui.find({ key: 'run-scripts/publish_site.py' })).toBeUndefined()
    await ui.press({ key: 'run-scripts/upstream.py' })
    expect(launches(called)).toHaveLength(0)
    expect(await ui.find(text(/Run “scripts\/upstream\.py”\?/))).toBeDefined()
    await ui.press({ key: 'confirm-cancel' })
    expect(launches(called)).toHaveLength(0)
    await ui.unmount()
  })
}

test('a press starts the script in its own Terminal tab in the worktree', async ($, on) => {
  const { called } = host(on, [TERMINAL, LIST, STOP, SHOW])
  await $.command.run({ command: 'run', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'run-dev' })
  expect(launches(called)).toHaveLength(1)
  expect(launches(called)[0]?.input).toMatchObject({ command: 'npm run dev', title: 'dev', cwd: 'C:\\src\\app\\.claude\\worktrees\\wt' })
  expect(String(launches(called)[0]?.input.consent)).toContain('pressed "dev"')
  expect(await ui.find({ key: 'stop-dev' })).toBeDefined()
  expect(await ui.find({ key: 'run-dev' })).toBeUndefined()

  await ui.press({ key: 'terminal-dev' })
  expect(called.at(-1)).toMatchObject({ tool: SHOW, input: { pane: 'terminal', tab_id: 'c1' } })
  await ui.unmount()
})

test('Stop stops a running script, and a new start closes its old tab', async ($, on) => {
  const { called } = host(on, [TERMINAL, LIST, STOP, SHOW])
  await $.command.run({ command: 'run', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'run-dev' })
  await ui.press({ key: 'stop-dev' })
  expect(called.at(-1)).toMatchObject({ tool: STOP, input: { tab_id: 'c1' } })
  expect(await ui.find({ key: 'stop-dev' })).toBeUndefined()

  await ui.press({ key: 'run-dev' })
  expect(called.some(one => one.tool === STOP && one.input.close === true && one.input.tab_id === 'c1')).toBe(true)
  expect(launches(called)).toHaveLength(2)
  await ui.unmount()
})

test('Cancel drops a script to confirm', async ($, on) => {
  const { called } = host(on)
  await $.command.run({ command: 'run', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'run-deploy' })
  expect(launches(called)).toHaveLength(0)
  expect(await ui.find(text(/Run “deploy”\?/))).toBeDefined()
  await ui.press({ key: 'confirm-cancel' })
  expect(await ui.find({ key: 'confirm-run' })).toBeUndefined()
  expect(launches(called)).toHaveLength(0)
  await ui.unmount()
})

test('a script to confirm runs only after Run is pressed', async ($, on) => {
  const { called } = host(on)
  await $.command.run({ command: 'run', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'run-deploy' })
  expect(launches(called)).toHaveLength(0)
  await ui.press({ key: 'confirm-run' })
  expect(launches(called)).toHaveLength(1)
  expect(launches(called)[0]?.input).toMatchObject({ command: 'npm run deploy', title: 'deploy', cwd: 'C:\\src\\app\\.claude\\worktrees\\wt\\web' })
  expect(String(launches(called)[0]?.input.consent)).toContain('confirmed "deploy"')
  expect(await ui.find({ key: 'confirm-run' })).toBeUndefined()
  await ui.unmount()
})

test('/run <name> starts a script, and one to confirm waits in the pane', async ($, on) => {
  const { called, opened } = host(on)
  const started = await $.command.run({ command: 'run', args: 'DEV', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  expect(started.text).toContain('dev started in its Terminal tab')
  expect(launches(called)[0]?.input).toMatchObject({ command: 'npm run dev', title: 'dev' })
  expect(String(launches(called)[0]?.input.consent)).toBe('The user typed /run dev.')

  const own = await $.command.run({ command: 'run', args: 'api', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  expect(own.text).toContain('press Run in the Scripts pane')

  const waiting = await $.command.run({ command: 'run', args: 'deploy', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  expect(waiting.text).toContain('press Run in the Scripts pane')
  expect(launches(called)).toHaveLength(1)
  expect(opened).toContain('script-launcher')

  const missing = await $.command.run({ command: 'run', args: 'nope', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  expect(missing.text).toContain('No script named “nope”')
})

test('without the Terminal tool the command is copied with its folder', async ($, on) => {
  const { called, copied, toasts } = host(on, [])
  await $.command.run({ command: 'run', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'run-dev' })
  expect(called).toEqual([])
  expect(copied).toEqual(["Set-Location -LiteralPath 'C:\\src\\app\\.claude\\worktrees\\wt'; npm run dev"])
  expect(toasts.at(-1)).toContain('the command is copied')
  await ui.unmount()
})

test('the model tools read the catalog and never skip a confirmation', async ($, on) => {
  const { called } = host(on)
  const catalog = await $.tool.call({ tool: 'mcp__script-launcher__catalog' } as never)
  expect(String(catalog.result)).toContain('## Servers')
  expect(String(catalog.result).indexOf('## Required setup')).toBeLessThan(String(catalog.result).indexOf('## Servers'))
  const ran = await $.tool.call({ tool: 'mcp__script-launcher__run', name: 'deploy' } as never)
  expect(String(ran.result)).toContain('asks for a confirmation')
  expect(launches(called)).toHaveLength(0)
  const dev = await $.tool.call({ tool: 'mcp__script-launcher__run', name: 'dev' } as never)
  expect(String(dev.result)).toContain('dev started')
  expect(launches(called)[0]?.input.consent).toBeUndefined()
  for (const name of ['api', 'lint', 'setup/install-tools.ps1']) {
    const refused = await $.tool.call({ tool: 'mcp__script-launcher__run', name } as never)
    expect(String(refused.result)).toContain('comes from the repository')
  }
  expect(launches(called)).toHaveLength(1)
})

test('the band opens the pane, shows what runs, and keeps the band beneath', async ($, on) => {
  host(on)
  on('ui.render', ($, e) => {
    const { Text } = $.ui.resolve(e)
    return <Text>engine band</Text>
  })
  await $.tool.call({ tool: 'mcp__script-launcher__run', name: 'dev' } as never)
  const ui = await $.ui.mount({ ...BAND, surface: 'terminal' } as never)
  expect((await ui.find({ key: 'open-scripts' }))?.text).toContain('Scripts')
  expect((await ui.find({ key: 'open-scripts' }))?.text).toContain('● dev')
  expect(await ui.find(text('engine band'))).toBeDefined()
  await ui.press({ key: 'open-scripts' })
  expect(await ui.find({ key: 'open-scripts' })).toBeUndefined()
  expect(await ui.find(text('engine band'))).toBeDefined()
  await ui.unmount()
})

test('a session where another command holds /run registers /scripts and names it', async ($, on) => {
  host(on)
  const registered: string[] = []
  on('command.list', () => ({ value: [{ name: 'run', description: 'A skill', source: 'user' }] }) as never)
  on('command.register', (_, e) => {
    registered.push(e.name)
    return { value: undefined } as never
  })
  on('tool.register', () => ({ value: undefined }) as never)
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start({ cwd: `${ROOT}/web`, surface: null, isInteractive: true })
  expect(registered).toEqual(['scripts'])
  const listed = await $.command.run({ command: 'scripts', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 120 } })
  expect(listed.text).toContain('from the Scripts pane or with /scripts <name>')
  const catalog = await $.tool.call({ tool: 'mcp__script-launcher__catalog' } as never)
  expect(String(catalog.result)).toContain('/scripts <name>')
})
