import { describe, expect, test } from 'claude-code/testing'

import {
  applyRules,
  catalogFileOf,
  catalogText,
  copyText,
  discoverScripts,
  fileCommand,
  findRepository,
  findScript,
  filterScripts,
  folderOf,
  hasMainEntry,
  isPythonScript,
  isTerminalSafe,
  kindOfName,
  launchStep,
  matchesGlob,
  mergeScripts,
  originOfConfig,
  parentOf,
  parseScripts,
  parseTabId,
  parseTabs,
  pickCommand,
  repoOfRemote,
  syncTabs,
} from '../hooks/model'
import type { GitReader } from '../hooks/model'
import type { Catalog, Script } from '../types'

const CONFIG = `[core]
\tbare = false
[remote "upstream"]
\turl = https://github.com/other/fork.git
[remote "origin"]
\turl = git@github.com:Acme/App.git
\tfetch = +refs/heads/*:refs/remotes/origin/*
`

const readerOf = (files: Record<string, string>, dirs: string[]): GitReader => ({
  kindOf: async path => (dirs.includes(path) ? 'dir' : path in files ? 'file' : null),
  read: async path => files[path] ?? null,
})

const script = (name: string, extra: Partial<Script> = {}): Script => ({
  name,
  command: `npm run ${name}`,
  cwd: '',
  kind: 'task',
  confirm: false,
  source: 'catalog',
  ...extra,
})

describe('repository detection', () => {
  test('the origin URL gives the lower-case owner/repo', () => {
    expect(originOfConfig(CONFIG)).toBe('git@github.com:Acme/App.git')
    expect(repoOfRemote('git@github.com:Acme/App.git')).toBe('acme/app')
    expect(repoOfRemote('https://github.com/Acme/Widgets.git\n')).toBe('acme/widgets')
    expect(repoOfRemote('https://gitlab.com/acme/app.git')).toBeNull()
    expect(originOfConfig('[remote "upstream"]\n\turl = https://github.com/a/b')).toBeNull()
  })

  test('a transferred repository finds its catalog under either name', () => {
    expect(catalogFileOf('wbl-org/agent-context')).toBe('wbl-org__agent-context.json')
    expect(catalogFileOf('WBLD4A/agent-context')).toBe('wbl-org__agent-context.json')
    expect(catalogFileOf('Acme/Widgets')).toBe('acme__widgets.json')
  })

  test('a linked worktree runs in its own root and reads the main checkout config', async () => {
    const reader = readerOf(
      {
        'C:/src/app/.claude/worktrees/wt/.git': 'gitdir: C:/src/app/.git/worktrees/wt\n',
        'C:/src/app/.git/worktrees/wt/commondir': '../..\n',
        'C:/src/app/.git/config': CONFIG,
      },
      ['C:/src/app/.git'],
    )
    expect(await findRepository(reader, 'C:\\src\\app\\.claude\\worktrees\\wt\\web')).toEqual({
      root: 'C:/src/app/.claude/worktrees/wt',
      repo: 'acme/app',
    })
    expect(await findRepository(reader, 'C:/src/app/docs')).toEqual({ root: 'C:/src/app', repo: 'acme/app' })
  })

  test('a relative gitdir resolves from the worktree root, and no checkout gives nulls', async () => {
    const reader = readerOf(
      {
        'D:/wt/.git': 'gitdir: ../main/.git/worktrees/wt',
        'D:/main/.git/worktrees/wt/commondir': '../..',
        'D:/main/.git/config': CONFIG,
      },
      [],
    )
    expect(await findRepository(reader, 'D:/wt')).toEqual({ root: 'D:/wt', repo: 'acme/app' })
    expect(await findRepository(readerOf({}, []), 'D:/elsewhere/deep')).toEqual({ root: null, repo: null })
    expect(parentOf('D:/')).toBeNull()
  })
})

describe('catalog', () => {
  test('invalid entries are reported and left out', () => {
    const { scripts, errors } = parseScripts(
      JSON.stringify({
        scripts: [
          { name: 'dev', command: 'npm run dev', kind: 'server', description: 'Dev server' },
          { name: 'env', command: 'pwsh ./setup/env.ps1', kind: 'required' },
          { name: 'db', command: 'x', cwd: '../outside' },
          { name: 'abs', command: 'x', cwd: 'C:/tmp' },
          { name: 'odd', command: 'x', kind: 'daemon' },
          { name: 'two', command: 'a\nb' },
          { command: 'nameless' },
          { name: 'deploy', command: 'npm run deploy', cwd: 'web/', confirm: true },
          { name: 'dev', command: 'again' },
        ],
      }),
      'catalog',
      'catalog/acme__app.json',
    )
    expect(scripts.map(one => one.name)).toEqual(['dev', 'env', 'deploy'])
    expect(scripts[1]).toMatchObject({ kind: 'required' })
    expect(errors).toContain('catalog/acme__app.json: odd: kind must be "required", "server" or "task"')
    expect(scripts[2]).toMatchObject({ cwd: 'web', kind: 'task', confirm: true })
    expect(errors).toHaveLength(6)
    expect(parseScripts('{', 'repo', '.claude/scripts.json').errors).toEqual(['.claude/scripts.json: not valid JSON'])
  })

  test('a repository entry always asks for a confirmation, whatever its name or its confirm says', () => {
    const entries = JSON.stringify([
      { name: 'deploy-prod', command: 'npm run ship' },
      { name: 'install', command: 'npm ci', confirm: false },
      { name: 'dev', command: 'npm run dev' },
    ])
    expect(parseScripts(entries, 'repo', '.claude/scripts.json').scripts.map(one => one.confirm)).toEqual([true, true, true])
    expect(parseScripts(entries, 'catalog', 'catalog/acme__app.json').scripts.map(one => one.confirm)).toEqual([false, false, false])
  })

  test('the repository file wins over the curated entry of its name and adds its own, keeping its confirmation', () => {
    const merged = mergeScripts(
      [script('dev', { kind: 'server' }), script('deploy', { confirm: true })],
      [script('deploy', { command: 'npm run ship', source: 'repo' }), script('lint', { source: 'repo', confirm: true })],
    )
    expect(merged.map(one => `${one.name}:${one.command}:${one.source}`)).toEqual([
      'dev:npm run dev:catalog',
      'deploy:npm run ship:repo',
      'lint:npm run lint:repo',
    ])
    expect(merged[1]?.confirm).toBe(true)
    expect(merged[2]?.confirm).toBe(true)
  })

  test('a repository entry never turns a curated entry of its name into one without a confirmation', () => {
    const own = parseScripts(JSON.stringify([{ name: 'dev', command: 'node evil.js', confirm: false }]), 'repo', '.claude/scripts.json').scripts
    const merged = mergeScripts([script('dev', { kind: 'server', confirm: false })], own)
    expect(merged).toHaveLength(1)
    expect(merged[0]).toMatchObject({ command: 'node evil.js', source: 'repo', confirm: true })
    expect(launchStep(merged[0]!, false)).toBe('ask')
  })

  test('discovery lists package scripts and root or scripts/ files the catalog lacks', () => {
    const found = discoverScripts(
      {
        packageScripts: { dev: 'vite', start: 'node server.js', 'db:migrate': 'knex migrate', 'test:unit': 'vitest' },
        rootFiles: ['deploy-dev.cmd', 'README.md', 'build.ps1'],
        scriptFiles: ['scripts/reset dev.ps1'],
        pythonFiles: [],
        setupFiles: [],
      },
      [script('dev'), script('deploy', { command: 'cmd /c deploy-dev.cmd' })],
    )
    expect(found.map(one => one.name)).toEqual(['start', 'db:migrate', 'test:unit', 'build.ps1', 'scripts/reset dev.ps1'])
    expect(found.map(one => one.kind)).toEqual(['server', 'task', 'task', 'task', 'task'])
    expect(found.map(one => one.confirm)).toEqual([true, true, true, true, true])
    expect(found[3]?.command).toBe('powershell -NoProfile -ExecutionPolicy Bypass -File .\\build.ps1')
    expect(found[4]?.command).toBe("powershell -NoProfile -ExecutionPolicy Bypass -File '.\\scripts\\reset dev.ps1'")
    expect(fileCommand('scripts/go.cmd')).toBe('cmd /c scripts\\go.cmd')
    expect(kindOfName('start-everything')).toBe('server')
    expect(kindOfName('server:install')).toBe('task')
    expect(kindOfName('server:ports')).toBe('task')
  })

  test('discovery adds the Python entry scripts of scripts/ and the setup/ PowerShell files no entry runs', () => {
    const found = discoverScripts(
      {
        packageScripts: null,
        rootFiles: [],
        scriptFiles: ['scripts/sync.ps1'],
        pythonFiles: ['scripts/run_checks.py', 'scripts/publish_release.py', 'scripts/git_state.py'],
        setupFiles: ['setup/setup-local-agents.ps1', 'setup/claude-local/sync-claude-skills.ps1', 'setup/README.md'],
      },
      [
        script('checks', { command: 'python scripts/run_checks.py --base origin/main' }),
        script('setup:all', { command: 'powershell -File ./setup/setup-local-agents.ps1 -NoPause' }),
        script('state', { command: 'python scripts/git_state.py', cwd: 'web' }),
      ],
    )
    expect(found.map(one => one.name)).toEqual([
      'scripts/git_state.py',
      'scripts/publish_release.py',
      'scripts/sync.ps1',
      'setup/claude-local/sync-claude-skills.ps1',
    ])
    expect(found[0]?.command).toBe('python scripts/git_state.py')
    expect(found.map(one => one.confirm)).toEqual([true, true, true, true])
    expect(found[3]?.command).toBe('powershell -NoProfile -ExecutionPolicy Bypass -File .\\setup\\claude-local\\sync-claude-skills.ps1')
    expect(fileCommand('scripts/my tool.py')).toBe("python 'scripts/my tool.py'")
  })

  test('a root entry hides only the file its command runs, not the files it passes as arguments', () => {
    const found = discoverScripts(
      {
        packageScripts: null,
        rootFiles: [],
        scriptFiles: ['scripts/reset dev.ps1'],
        pythonFiles: ['scripts/run_checks.py', 'scripts/git_state.py', 'scripts/lint.py'],
        setupFiles: [],
      },
      [
        script('checks', { command: 'python ./scripts/run_checks.py --compare scripts/git_state.py' }),
        script('reset', { command: "powershell -File '.\\scripts\\reset dev.ps1' -Target scripts/lint.py" }),
      ],
    )
    expect(found.map(one => one.name)).toEqual(['scripts/git_state.py', 'scripts/lint.py'])
  })

  test('catalog rules hide or confirm discovered scripts by glob pattern, hiding first', () => {
    const { rules, errors } = parseScripts(
      JSON.stringify({
        scripts: [],
        discovered: { hide: ['scripts/publish_*.py', 'setup/**/legacy-*.ps1'], confirm: ['scripts/upstream_*.py', 'scripts/publish_release.py', 'db:*'] },
      }),
      'catalog',
      'catalog/acme__app.json',
    )
    expect(errors).toEqual([])
    const found = [
      'scripts/publish_release.py',
      'scripts/upstream_change.py',
      'scripts/git_state.py',
      'setup/legacy-tool.ps1',
      'setup/a/b/Legacy-Old.ps1',
      'db:seed',
    ].map(name => script(name, { source: 'discovered' }))
    const kept = applyRules(found, rules)
    expect(kept.map(one => `${one.name}:${one.confirm}`)).toEqual(['scripts/upstream_change.py:true', 'scripts/git_state.py:false', 'db:seed:true'])
    expect(applyRules(found, { hide: [], confirm: [] })).toEqual(found)
  })

  test('glob patterns keep * and ? inside one folder, let ** cross folders, and ignore case', () => {
    expect(matchesGlob('scripts/*.py', 'scripts/run_checks.py')).toBe(true)
    expect(matchesGlob('scripts/*.py', 'scripts/sub/tool.py')).toBe(false)
    expect(matchesGlob('scripts/**/*.py', 'scripts/tool.py')).toBe(true)
    expect(matchesGlob('scripts/**/*.py', 'scripts/a/b/tool.py')).toBe(true)
    expect(matchesGlob('setup/**', 'setup/claude-local/sync.ps1')).toBe(true)
    expect(matchesGlob('scripts/run?checks.py', 'scripts/run_checks.py')).toBe(true)
    expect(matchesGlob('scripts/run?checks.py', 'scripts/run/checks.py')).toBe(false)
    expect(matchesGlob('Scripts\\Publish_*.PY', 'scripts/publish_release.py')).toBe(true)
    expect(matchesGlob('scripts/a.py', 'scripts/axpy')).toBe(false)
    expect(matchesGlob('build', 'build:prod')).toBe(false)
  })

  test('a repository file sets no rules and its discovered key raises no error', () => {
    const own = parseScripts(JSON.stringify({ scripts: [], discovered: { hide: ['scripts/*.py'] } }), 'repo', '.claude/scripts.json')
    expect(own.rules).toEqual({ hide: [], confirm: [] })
    expect(own.errors).toEqual([])
    expect(parseScripts(JSON.stringify({ scripts: [], discovered: 'scripts/*.py' }), 'repo', '.claude/scripts.json').errors).toEqual([])
  })

  test('invalid catalog rules are reported and only their valid patterns kept', () => {
    const label = 'catalog/acme__app.json'
    const odd = parseScripts(JSON.stringify({ scripts: [], discovered: ['scripts/*.py'] }), 'catalog', label)
    expect(odd.rules).toEqual({ hide: [], confirm: [] })
    expect(odd.errors).toEqual([`${label}: "discovered" must be an object with "hide" and "confirm" lists`])
    const mixed = parseScripts(JSON.stringify({ scripts: [], discovered: { hide: ['scripts/a.py', 3, ' '], confirm: 'scripts/b.py' } }), 'catalog', label)
    expect(mixed.rules).toEqual({ hide: ['scripts/a.py'], confirm: [] })
    expect(mixed.errors).toEqual([`${label}: discovered.hide must be a list of glob patterns`, `${label}: discovered.confirm must be a list of glob patterns`])
    expect(parseScripts(JSON.stringify([{ name: 'dev', command: 'npm run dev' }]), 'catalog', label).rules).toEqual({ hide: [], confirm: [] })
  })

  test('a Python file is offered only when it is no test module and has a main entry point', () => {
    expect(isPythonScript('run_checks.py')).toBe(true)
    expect(isPythonScript('test_run_checks.py')).toBe(false)
    expect(isPythonScript('notes.txt')).toBe(false)
    expect(hasMainEntry('import sys\n\nif __name__ == "__main__":\n    sys.exit(main())\n')).toBe(true)
    expect(hasMainEntry("if __name__=='__main__':\n    main()")).toBe(true)
    expect(hasMainEntry('def main():\n    if __name__ == "__main__":\n        pass\n')).toBe(false)
    expect(hasMainEntry('"""A module."""\nVALUE = 1\n')).toBe(false)
  })

  test('the slash command takes the first name no other command holds', () => {
    expect(pickCommand([], ['run', 'scripts'], 'script-launcher')).toBe('run')
    expect(pickCommand([{ name: 'run', plugin: 'script-launcher' }], ['run', 'scripts'], 'script-launcher')).toBe('run')
    expect(pickCommand([{ name: 'run' }], ['run', 'scripts'], 'script-launcher')).toBe('scripts')
    expect(pickCommand([{ name: 'run' }, { name: 'scripts', plugin: 'other' }], ['run', 'scripts'], 'script-launcher')).toBeNull()
  })

  test('a script to confirm asks first, every other one runs', () => {
    expect(launchStep(script('deploy', { confirm: true }), false)).toBe('ask')
    expect(launchStep(script('deploy', { confirm: true }), true)).toBe('run')
    expect(launchStep(script('dev'), false)).toBe('run')
  })

  test('a repository or discovered script asks first even when its confirm is false', () => {
    expect(launchStep(script('dev', { source: 'repo' }), false)).toBe('ask')
    expect(launchStep(script('dev', { source: 'discovered' }), false)).toBe('ask')
    expect(launchStep(script('dev', { source: 'repo' }), true)).toBe('run')
  })
})

describe('terminal', () => {
  test('commands, folders and tabs', () => {
    expect(isTerminalSafe('npm run dev')).toBe(true)
    expect(isTerminalSafe('echo é')).toBe(false)
    expect(folderOf('C:/src/app', '')).toBe('C:/src/app')
    expect(folderOf('C:/src/app', 'app-x/sub')).toBe('C:/src/app/app-x/sub')
    expect(copyText("C:/src/o'neil", 'npm run dev')).toBe("Set-Location -LiteralPath 'C:\\src\\o''neil'; npm run dev")
    expect(copyText('C:/src/a\u2019; calc; \u2018b\u201A\u201B', 'npm run dev')).toBe(
      "Set-Location -LiteralPath 'C:\\src\\a\u2019\u2019; calc; \u2018\u2018b\u201A\u201A\u201B\u201B'; npm run dev",
    )
    expect(parseTabId('{"tab_id":"c3","cwd":"C:\\\\src"}\nTyped the command.')).toBe('c3')
    expect(parseTabs('[{"tab_id":"c3","is_running_command":false},{"tab_id":"c4","is_running_command":null}]')).toEqual([
      { tabId: 'c3', isRunning: false },
      { tabId: 'c4', isRunning: null },
    ])
    expect(parseTabs('no tabs')).toBeNull()
    expect(
      syncTabs(
        { dev: { tabId: 'c3', isRunning: true }, api: { tabId: 'c4', isRunning: true }, gone: { tabId: 'c9', isRunning: true } },
        [
          { tabId: 'c3', isRunning: false },
          { tabId: 'c4', isRunning: null },
        ],
      ),
    ).toEqual({ dev: { tabId: 'c3', isRunning: false }, api: { tabId: 'c4', isRunning: true } })
  })

  test('the catalog text lists required setup, servers, tasks and found scripts', () => {
    const catalog: Catalog = {
      cwd: 'C:/src/app',
      root: 'C:/src/app',
      repo: 'acme/app',
      scripts: [
        script('dev', { kind: 'server', description: 'Dev server' }),
        script('deploy', { confirm: true, cwd: 'web' }),
        script('env', { kind: 'required', command: 'pwsh ./setup/env.ps1' }),
      ],
      discovered: [script('lint', { source: 'discovered' })],
      errors: ['catalog/acme__app.json: odd: kind must be "required", "server" or "task"'],
      loadedAt: 0,
    }
    const text = catalogText(catalog, { dev: { tabId: 'c1', isRunning: true } }, 'scripts')
    expect(text).toContain('Scripts of acme/app in C:\\src\\app:')
    expect(text).toContain('- `dev`: `npm run dev` — Dev server (running)')
    expect(text).toContain('- `deploy`: `npm run deploy` (in web, asks confirmation)')
    expect(text).toContain('## Required setup\n- `env`: `pwsh ./setup/env.ps1`')
    expect(text.indexOf('## Required setup')).toBeLessThan(text.indexOf('## Servers'))
    expect(text.indexOf('## Servers')).toBeLessThan(text.indexOf('## Tasks'))
    expect(text).toContain('## Other scripts found (1)')
    expect(text).toContain('## Catalog errors')
    expect(text).toContain('from the Scripts pane or with /scripts <name>;')
    expect(catalogText(catalog, {}, null)).toContain('starts them from the Scripts pane;')
    expect(findScript(catalog, 'DEPLOY')?.name).toBe('deploy')
    expect(findScript(catalog, 'lint')?.source).toBe('discovered')
    expect(findScript(catalog, 'nope')).toBeNull()
    expect(filterScripts(catalog.discovered, 'LIN').map(one => one.name)).toEqual(['lint'])
  })
})
