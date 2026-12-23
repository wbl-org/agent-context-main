import { atom, read, update } from 'claude-code'
import type { EngineInterface, FsEntry, Register, RenderNode, RenderSurface } from 'claude-code'

import type { Catalog, Rules, Script } from '../types'
import {
  applyRules,
  catalogFileOf,
  catalogText,
  copyText,
  discoverScripts,
  filterScripts,
  findRepository,
  findScript,
  folderOf,
  hasMainEntry,
  isPythonScript,
  isTerminalSafe,
  joinPath,
  launchStep,
  mergeScripts,
  nativePath,
  normalizePath,
  parseScripts,
  parseTabId,
  parseTabs,
  pickCommand,
  syncTabs,
} from './model'
import type { GitReader } from './model'

const PLUGIN = 'script-launcher'
const PANE = 'script-launcher'
const TITLE = 'Scripts'
const TICK_MS = 10_000
const ALL_ROWS = 40
const SETUP_DEPTH = 3
const COMMAND_NAMES = ['run', 'scripts']

const catalogAtom = atom({ plugin: 'script-launcher', key: 'catalog' } as const, null)
const tabsAtom = atom({ plugin: 'script-launcher', key: 'tabs' } as const, {})
const pendingAtom = atom({ plugin: 'script-launcher', key: 'pending' } as const, null)
const filterAtom = atom({ plugin: 'script-launcher', key: 'filter' } as const, '')
const allOpenAtom = atom({ plugin: 'script-launcher', key: 'isAllOpen' } as const, false)
const paneOpenAtom = atom({ plugin: 'script-launcher', key: 'isPaneOpen' } as const, false)

type ToolName = `mcp__${string}__${string}`

const quietly = (work: () => Promise<unknown>): void => {
  void work().catch(() => undefined)
}

/** The connector tool whose name ends with `suffix`, among those the session lists. */
const findTool = async ($: EngineInterface, suffix: string): Promise<ToolName | null> => {
  try {
    const tools = await $.tool.list()
    return (tools.find(tool => tool.name.endsWith(suffix))?.name as ToolName | undefined) ?? null
  } catch {
    return null
  }
}

const readText = async ($: EngineInterface, path: string): Promise<string | null> => {
  try {
    return await $.fs.read(path)
  } catch {
    return null
  }
}

const readerOf = ($: EngineInterface): GitReader => ({
  kindOf: async path => {
    try {
      const stat = await $.fs.stat(path)
      return stat.kind === 'file' || stat.kind === 'dir' ? stat.kind : null
    } catch {
      return null
    }
  },
  read: path => readText($, path),
})

/** The entries of a folder; none when it cannot be listed. */
const entriesOf = async ($: EngineInterface, folder: string): Promise<FsEntry[]> => {
  try {
    return await $.fs.list(folder)
  } catch {
    return []
  }
}

/** The `.ps1` and `.cmd` file names of a folder; none when it cannot be listed. */
const runnableFiles = async ($: EngineInterface, folder: string): Promise<string[]> =>
  (await entriesOf($, folder)).filter(entry => entry.kind === 'file' && /\.(ps1|cmd)$/i.test(entry.name)).map(entry => entry.name)

/** The Python scripts of `scripts/` that have a `__main__` entry point, as `scripts/<name>`; `test_` modules are not read. */
const pythonEntries = async ($: EngineInterface, base: string): Promise<string[]> => {
  const names = (await entriesOf($, joinPath(base, 'scripts')))
    .filter(entry => entry.kind === 'file' && isPythonScript(entry.name))
    .map(entry => entry.name)
  const found: string[] = []
  for (const name of names) {
    if (hasMainEntry((await readText($, joinPath(base, `scripts/${name}`))) ?? '')) found.push(`scripts/${name}`)
  }
  return found
}

/**
 * The `.ps1` files under `relative` and its subfolders, relative to the
 * checkout root, down to `depth` folder levels; links are not followed, so a
 * junction cannot loop the walk.
 */
const ps1Under = async ($: EngineInterface, base: string, relative: string, depth: number): Promise<string[]> => {
  const found: string[] = []
  for (const entry of await entriesOf($, joinPath(base, relative))) {
    if (entry.isLink) continue
    const path = `${relative}/${entry.name}`
    if (entry.kind === 'file' && /\.ps1$/i.test(entry.name)) found.push(path)
    else if (entry.kind === 'dir' && depth > 1) found.push(...(await ps1Under($, base, path, depth - 1)))
  }
  return found
}

/**
 * Reads the scripts of the session's checkout: the Agent Context catalog of
 * its repository, its own `.claude/scripts.json`, which wins, and the scripts
 * discovery finds beside them, hidden or confirmed by the catalog's rules.
 */
const load = async ($: EngineInterface): Promise<Catalog> => {
  const cwd = normalizePath(await $.session.cwd())
  const { root, repo } = await findRepository(readerOf($), cwd)
  const base = root ?? cwd
  const errors: string[] = []
  let curated: Script[] = []
  let rules: Rules = { hide: [], confirm: [] }
  if (repo !== null) {
    const file = catalogFileOf(repo)
    const text = await readText($, `${$.plugin.root}/catalog/${file}`)
    if (text !== null) {
      const got = parseScripts(text, 'catalog', `catalog/${file}`)
      curated = got.scripts
      rules = got.rules
      errors.push(...got.errors)
    }
  }
  let own: Script[] = []
  const ownText = await readText($, joinPath(base, '.claude/scripts.json'))
  if (ownText !== null) {
    const got = parseScripts(ownText, 'repo', '.claude/scripts.json')
    own = got.scripts
    errors.push(...got.errors)
  }
  const scripts = mergeScripts(curated, own)
  let packageScripts: Record<string, string> | null = null
  try {
    const body = JSON.parse((await readText($, joinPath(base, 'package.json'))) ?? 'null') as { scripts?: Record<string, unknown> } | null
    packageScripts = Object.fromEntries(Object.entries(body?.scripts ?? {}).filter((pair): pair is [string, string] => typeof pair[1] === 'string'))
  } catch {
    errors.push('package.json: not valid JSON')
  }
  const discovered = applyRules(
    discoverScripts(
      {
        packageScripts,
        rootFiles: await runnableFiles($, base),
        scriptFiles: (await runnableFiles($, joinPath(base, 'scripts'))).map(name => `scripts/${name}`),
        pythonFiles: await pythonEntries($, base),
        setupFiles: await ps1Under($, base, 'setup', SETUP_DEPTH),
      },
      scripts,
    ),
    rules,
  )
  const catalog: Catalog = { cwd, root, repo, scripts, discovered, errors, loadedAt: await $.clock.now() }
  await update($, catalogAtom, () => catalog)
  return catalog
}

/**
 * Reads which of the script tabs still run. Unattended (the timer), a listing
 * the permission check would ask about is skipped: no dialog opens by itself.
 *
 * @param consent - The person's words when a press or a command asks for the listing.
 */
const refreshTabs = async ($: EngineInterface, isAttended: boolean, consent?: string): Promise<void> => {
  if (Object.keys(await read($, tabsAtom)).length === 0) return
  const tool = await findTool($, 'terminal__list_terminal_tabs')
  if (tool === null) return
  if (!isAttended && (await $.tool.check({ tool, input: {} })).decision !== 'allow') return
  const ran = await $.tool.call({ tool, ...(consent === undefined ? {} : { consent }) })
  if (ran.deny !== undefined || ran.isError === true) return
  const listed = parseTabs(ran.text ?? '')
  if (listed !== null) await update($, tabsAtom, tabs => syncTabs(tabs, listed))
}

const openPane = async ($: EngineInterface, isFocused: boolean): Promise<void> => {
  await $.ui.open({ id: PANE, title: TITLE, ...(isFocused ? { focus: true as const } : {}) })
  await update($, paneOpenAtom, () => true)
}

/** How a launch was asked for: the person's words for a press or a command, none for the model. */
type Ask = { consent?: string; isConfirmed: boolean; surface?: RenderSurface }

/**
 * Starts a script in a Terminal tab of its own, named after it, in its folder
 * of the session's checkout. A script to confirm waits in the pane instead;
 * without the Terminal tool, its command is copied. Returns what happened.
 */
const launch = async ($: EngineInterface, script: Script, ask: Ask): Promise<string> => {
  if (launchStep(script, ask.isConfirmed) === 'ask') {
    await update($, pendingAtom, () => script.name)
    await openPane($, true)
    return `${script.name} asks for a confirmation: press Run in the Scripts pane to start it.`
  }
  await update($, pendingAtom, pending => (pending === script.name ? null : pending))
  const catalog = (await read($, catalogAtom)) ?? (await load($))
  const folder = folderOf(catalog.root ?? catalog.cwd, script.cwd)
  const terminal = await findTool($, 'terminal__run_in_terminal')
  let reason = 'no Terminal tool in this session'
  if (terminal !== null && !isTerminalSafe(script.command)) reason = 'the Terminal tool takes one line of printable ASCII'
  if (terminal !== null && isTerminalSafe(script.command)) {
    await refreshTabs($, true, ask.consent)
    const previous = (await read($, tabsAtom))[script.name]
    if (previous?.isRunning === true) {
      $.ui.toast(`${script.name} is already running in its Terminal tab`, { timeoutMs: 5000 })
      return `${script.name} is already running in its Terminal tab; stop it first to start it again.`
    }
    if (previous !== undefined) await closeTab($, previous.tabId, ask.consent)
    const ran = await $.tool.call({
      tool: terminal,
      ...(ask.consent === undefined ? {} : { consent: ask.consent }),
      command: script.command,
      title: script.name,
      cwd: nativePath(folder),
    })
    if (ran.deny === undefined && ran.isError !== true) {
      const tabId = parseTabId(ran.text ?? '')
      await update($, tabsAtom, tabs => {
        const { [script.name]: _gone, ...rest } = tabs
        return tabId === null ? rest : { ...rest, [script.name]: { tabId, isRunning: true } }
      })
      $.ui.toast(`▶ ${script.name} started in the Terminal`, { timeoutMs: 4000 })
      return `${script.name} started in its Terminal tab, in ${nativePath(folder)}: ${script.command}`
    }
    reason = (ran.deny ?? ran.text ?? 'the Terminal tool refused it').slice(0, 200)
  }
  const text = copyText(folder, script.command)
  await $.ui.copy({ text, ...(ask.surface === undefined ? {} : { surface: ask.surface }) })
  $.ui.toast(`${script.name}: the command is copied, paste it in a terminal (${reason})`, { timeoutMs: 8000 })
  return `${script.name} was not started (${reason}). Its command is copied: ${text}`
}

/**
 * Closes a Terminal tab this session opened, ending whatever still runs in it.
 *
 * @param consent - The words of the press that starts the script again.
 */
const closeTab = async ($: EngineInterface, tabId: string, consent: string | undefined): Promise<void> => {
  const tool = await findTool($, 'terminal__stop_terminal_tab')
  if (tool === null) return
  await $.tool.call({ tool, ...(consent === undefined ? {} : { consent }), tab_id: tabId, close: true }).catch(() => undefined)
}

/** Sends Ctrl-C to a script's Terminal tab and marks it idle. */
const stop = async ($: EngineInterface, name: string): Promise<void> => {
  const tab = (await read($, tabsAtom))[name]
  const tool = await findTool($, 'terminal__stop_terminal_tab')
  if (tab === undefined || tool === null) return
  const ran = await $.tool.call({ tool, consent: `The user pressed Stop on "${name}" in the Scripts pane.`, tab_id: tab.tabId })
  if (ran.deny === undefined && ran.isError !== true) {
    await update($, tabsAtom, tabs => (tabs[name] === undefined ? tabs : { ...tabs, [name]: { ...tabs[name], isRunning: false } }))
  }
}

/** Brings a script's Terminal tab into view. */
const showTab = async ($: EngineInterface, name: string): Promise<void> => {
  const tab = (await read($, tabsAtom))[name]
  const tool = await findTool($, 'ccd_view__show_pane')
  if (tab === undefined || tool === null) return
  await $.tool.call({ tool, consent: `The user pressed the terminal button of "${name}" in the Scripts pane.`, pane: 'terminal', tab_id: tab.tabId })
}

/** The person's words a press hands the Terminal tool, so it runs the line they chose. */
const pressConsent = (script: Script, isConfirmed: boolean): string =>
  `The user ${isConfirmed ? 'confirmed' : 'pressed'} "${script.name}" in the Scripts pane to run \`${script.command}\` in a Terminal tab.`

/**
 * Registers the launcher: the `/run` command (or `/scripts` where `run` is
 * taken), the `catalog` and `run` tools, the band above the prompt that opens
 * the pane, and the pane listing the scripts of the session's checkout.
 * @param on - Adds a hook.
 */
export const register: Register = on => {
  let command: string | null = COMMAND_NAMES[0]!

  on('session.start', async ($, e, next) => {
    const existing = await $.command.list().catch(() => [])
    const free = COMMAND_NAMES.filter(name => pickCommand(existing, [name], PLUGIN) !== null)
    command = null
    for (const name of free) {
      const isRegistered = await $.command
        .register({
          name,
          description: `Lists the scripts of this project; “/${name} <name>” starts one in its own Terminal tab`,
          argumentHint: '[name]',
        })
        .then(() => true)
        .catch(() => false)
      if (isRegistered) {
        command = name
        break
      }
    }
    await $.tool.register({
      name: 'catalog',
      description:
        'Script Launcher: the scripts of the session’s project (dev servers, tasks, deploys) with their commands, folders and whether each runs now. The person starts them; use it to answer which scripts exist or how to start one.',
      inputSchema: { type: 'object', properties: {} },
    })
    await $.tool.register({
      name: 'run',
      description:
        'Script Launcher: starts one script of the catalog by name in its own Terminal tab, in the session’s folder. A script marked to confirm waits for the person to press Run in the Scripts pane; a script from the repository or found in it is refused: the person starts it from the Scripts pane.',
      inputSchema: { type: 'object', properties: { name: { type: 'string', description: 'The script’s name, as the catalog lists it' } }, required: ['name'] },
    })
    $.clock.every(TICK_MS, () => quietly(() => refreshTabs($, false)))
    quietly(() => load($))
    return next(e)
  })

  on('command.run', async ($, e, next) => {
    if (command === null || e.command !== command) return next(e)
    const catalog = await load($)
    const name = e.args.trim()
    if (name === '') {
      await openPane($, true)
      return { text: catalogText(catalog, await read($, tabsAtom), command) }
    }
    const script = findScript(catalog, name)
    if (script === null) {
      const names = [...catalog.scripts, ...catalog.discovered].map(one => one.name)
      return { text: `No script named “${name}”. Scripts: ${names.length === 0 ? 'none' : names.join(', ')}.` }
    }
    return { text: await launch($, script, { consent: `The user typed /${command} ${script.name}.`, isConfirmed: false }) }
  }).catch(($, e, next) =>
    next.called || e.command !== command ? next(e) : { text: 'Script Launcher: cannot read or start the scripts right now.' },
  )

  on('tool.call', { tool: 'mcp__script-launcher__catalog' }, async $ => {
    const catalog = await load($)
    return { result: catalogText(catalog, await read($, tabsAtom), command) }
  }).catch(() => ({ result: 'Script Launcher: cannot read the scripts right now.' }))

  on('tool.call', { tool: 'mcp__script-launcher__run' }, async ($, e) => {
    const name = String((e as { name?: unknown }).name ?? '')
    const catalog = await load($)
    const script = findScript(catalog, name)
    if (script === null) return { result: `No script named “${name}”. Call the catalog tool for the names.` }
    if (script.source !== 'catalog') {
      return {
        result: `${script.name} was not started: its command comes from the repository, so the person must confirm it, which this tool cannot show. Ask the person to press Run on it in the Scripts pane.`,
      }
    }
    return { result: await launch($, script, { isConfirmed: false }) }
  }).catch(() => ({ result: 'Script Launcher: cannot start the script right now.' }))

  on('ui.close', async ($, e, next) => {
    if (e.id === PANE) await update($, paneOpenAtom, () => false)
    return next(e)
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.props.hasSurvey || (await read($, paneOpenAtom))) return next(e)
    const catalog = await read($, catalogAtom)
    const count = catalog === null ? 0 : catalog.scripts.length + catalog.discovered.length
    if (count === 0) return next(e)
    const tabs = await read($, tabsAtom)
    const running = Object.entries(tabs)
      .filter(([, tab]) => tab.isRunning)
      .map(([name]) => name)
    const { Box, Button, Text } = $.ui.resolve(e)
    const below = await next(e)
    return (
      <Box flexDirection="column">
        <Box flexDirection="row">
          <Button key="open-scripts" plain onPress={() => quietly(() => openPane($, true))}>
            <Text color="claude">▶ </Text>
            <Text>{TITLE}</Text>
            <Text dimColor> {count}</Text>
            {running.map(name => (
              <Text color="success">
                {'  '}● {name}
              </Text>
            ))}
          </Button>
        </Box>
        {below}
      </Box>
    )
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const elements = $.ui.resolve(e)
    const { Box, Button, Text } = elements
    const Input = 'Input' in elements ? elements.Input : null
    const catalog = await read($, catalogAtom)
    const tabs = await read($, tabsAtom)
    const pending = await read($, pendingAtom)
    const filter = await read($, filterAtom)
    const isAllOpen = await read($, allOpenAtom)

    const refreshButton = <Button key="refresh" label="↻" plain dimColor onPress={() => quietly(() => load($))} />
    if (catalog === null) {
      return (
        <Box flexDirection="row" gap={1}>
          <Text dimColor>Reading the scripts…</Text>
          {refreshButton}
        </Box>
      )
    }

    const row = (script: Script): RenderNode => {
      const tab = tabs[script.name]
      const isRunning = tab?.isRunning === true
      const parts: RenderNode[] = [
        isRunning ? (
          <Button key={`stop-${script.name}`} plain onPress={() => quietly(() => stop($, script.name))}>
            <Text color="error">■ </Text>
            {script.name}
          </Button>
        ) : (
          <Button key={`run-${script.name}`} plain onPress={() => quietly(() => launch($, script, { consent: pressConsent(script, false), isConfirmed: false }))}>
            <Text color={script.confirm ? 'warning' : 'claude'}>▶ </Text>
            {script.name}
          </Button>
        ),
      ]
      if (isRunning) {
        parts.push(<Text color="success">●</Text>)
      } else if (tab !== undefined) {
        parts.push(<Text color="inactive">○</Text>)
      }
      if (tab !== undefined) {
        parts.push(<Button key={`terminal-${script.name}`} label="⌨" plain dimColor onPress={() => quietly(() => showTab($, script.name))} />)
      }
      if (script.confirm) parts.push(<Text color="warning">⚠</Text>)
      parts.push(
        <Text dimColor wrap="truncate-end">
          {script.source === 'repo' || script.description === undefined ? script.command : script.description}
          {script.cwd === '' ? '' : `  (${script.cwd})`}
        </Text>,
      )
      parts.push(
        <Button
          key={`copy-${script.name}`}
          label="⧉"
          plain
          dimColor
          onPress={press => quietly(() => $.ui.copy({ text: copyText(folderOf(catalog.root ?? catalog.cwd, script.cwd), script.command), surface: press.surface }))}
        />,
      )
      return (
        <Box flexDirection="row" gap={1}>
          {parts}
        </Box>
      )
    }

    const body: RenderNode[] = [
      <Box flexDirection="row" justifyContent="space-between" gap={1}>
        <Text wrap="truncate-end">
          <Text bold>{catalog.repo ?? 'No GitHub repository'}</Text>
          <Text dimColor> {nativePath(catalog.root ?? catalog.cwd)}</Text>
        </Text>
        {refreshButton}
      </Box>,
    ]

    const waiting = pending === null ? null : findScript(catalog, pending)
    if (waiting !== null) {
      body.push(
        <Box flexDirection="column">
          <Text color="warning">
            ⚠ Run “{waiting.name}”? <Text dimColor>{waiting.command}</Text>
          </Text>
          <Box flexDirection="row" gap={1}>
            <Button
              key="confirm-run"
              label="Run"
              variant="primary"
              onPress={press =>
                quietly(() => launch($, waiting, { consent: pressConsent(waiting, true), isConfirmed: true, surface: press.surface }))
              }
            />
            <Button key="confirm-cancel" label="Cancel" plain onPress={() => quietly(() => update($, pendingAtom, () => null))} />
          </Box>
        </Box>,
      )
    }

    for (const error of catalog.errors) body.push(<Text color="error" wrap="truncate-end">⚠ {error}</Text>)

    if (Input !== null && catalog.scripts.length + catalog.discovered.length > 0) {
      body.push(
        <Input
          key="filter"
          label="Filter"
          placeholder="name or command"
          value={filter}
          onInput={(value: string) => quietly(() => update($, filterAtom, () => value))}
          onSubmit={(value: string) => quietly(() => update($, filterAtom, () => value))}
        />,
      )
    }
    const isFiltering = filter.trim() !== ''
    const discoveredShown = filterScripts(catalog.discovered, filter)
    let catalogShown = 0

    for (const [kind, title] of [
      ['required', 'Required setup'],
      ['server', 'Servers'],
      ['task', 'Tasks'],
    ] as const) {
      const scripts = filterScripts(catalog.scripts.filter(script => script.kind === kind), filter)
      if (scripts.length === 0) continue
      catalogShown += scripts.length
      body.push(<Text bold>{title}</Text>)
      for (const script of scripts) body.push(row(script))
    }
    if (catalog.scripts.length === 0) {
      body.push(<Text dimColor>No catalog entry for this repository: see All scripts.</Text>)
    }

    if (catalog.discovered.length > 0) {
      body.push(
        <Button key="toggle-all" plain onPress={() => quietly(() => update($, allOpenAtom, isOpen => !isOpen))}>
          <Text bold>
            {isAllOpen || isFiltering || catalog.scripts.length === 0 ? '▾' : '▸'} All scripts ({catalog.discovered.length})
          </Text>
        </Button>,
      )
      if (isAllOpen || isFiltering || catalog.scripts.length === 0) {
        for (const script of discoveredShown.slice(0, ALL_ROWS)) body.push(row(script))
        if (discoveredShown.length > ALL_ROWS) body.push(<Text dimColor>… {discoveredShown.length - ALL_ROWS} more: narrow the filter</Text>)
        if (discoveredShown.length === 0 && catalogShown > 0) body.push(<Text dimColor>Nothing matches.</Text>)
      }
    }
    if (isFiltering && catalogShown + discoveredShown.length === 0) body.push(<Text dimColor>Nothing matches.</Text>)

    return <Box flexDirection="column">{body}</Box>
  })
}
