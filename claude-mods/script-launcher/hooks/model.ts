import type { Catalog, Kind, Rules, Script, Source, TabInfo } from '../types'

const slashed = (path: string): string => path.replace(/\\/g, '/')

const prefixOf = (path: string): string => /^[A-Za-z]:\//.exec(path)?.[0] ?? (path.startsWith('//') ? '//' : path.startsWith('/') ? '/' : '')

/**
 * Whether a path is absolute: a drive root, a network share or `/`.
 * @param path - A path with either slash.
 * @returns True when the path does not depend on a current folder.
 */
export const isAbsolute = (path: string): boolean => prefixOf(slashed(path)) !== ''

/**
 * A path with forward slashes and its `.` and `..` parts resolved.
 * @param path - A path with either slash; a `..` above its root is dropped.
 * @returns The path without empty, `.` or `..` parts, keeping its root.
 */
export const normalizePath = (path: string): string => {
  const whole = slashed(path)
  const prefix = prefixOf(whole)
  const parts: string[] = []
  for (const part of whole.slice(prefix.length).split('/')) {
    if (part === '' || part === '.') continue
    if (part === '..') parts.pop()
    else parts.push(part)
  }
  return prefix + parts.join('/')
}

/**
 * `relative` under `base`, or `relative` itself when it is absolute.
 * @param base - The folder a relative path starts from.
 * @param relative - The path to resolve.
 * @returns The normalized joined path.
 */
export const joinPath = (base: string, relative: string): string =>
  isAbsolute(relative) ? normalizePath(relative) : normalizePath(`${slashed(base)}/${relative}`)

/**
 * The folder holding a path.
 * @param path - A file or folder path.
 * @returns The parent folder, or null at a root.
 */
export const parentOf = (path: string): string | null => {
  const whole = normalizePath(path)
  const prefix = prefixOf(whole)
  const rest = whole.slice(prefix.length)
  if (rest === '') return null
  const cut = rest.lastIndexOf('/')
  return prefix + (cut < 0 ? '' : rest.slice(0, cut))
}

/**
 * A Windows path with backslashes, any other path unchanged.
 * @param path - A normalized path.
 * @returns The path as Windows tools print it when it starts with a drive letter.
 */
export const nativePath = (path: string): string => (/^[A-Za-z]:\//.test(path) ? path.replace(/\//g, '\\') : path)

/**
 * The GitHub repository of a remote URL.
 * @param url - An HTTPS or SSH remote URL.
 * @returns The lower-case `owner/repo`, or null for another host.
 */
export const repoOfRemote = (url: string): string | null => {
  const match = /github\.com[:/]([^/\s]+)\/([^/\s]+?)(?:\.git)?\/?\s*$/i.exec(url.trim())
  return match === null ? null : `${match[1]}/${match[2]}`.toLowerCase()
}

/**
 * The `url` of `[remote "origin"]` in a Git config file.
 * @param text - The config file's content.
 * @returns The origin URL, or null when the file has no origin remote.
 */
export const originOfConfig = (text: string): string | null => {
  let isOrigin = false
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim()
    if (line.startsWith('[')) {
      isOrigin = /^\[remote\s+"origin"\]$/i.test(line)
      continue
    }
    const url = isOrigin ? /^url\s*=\s*(.+)$/i.exec(line) : null
    if (url !== null) return url[1]!.trim()
  }
  return null
}

/**
 * The target of a linked worktree's `.git` file.
 * @param text - The `.git` file's content, `gitdir: <path>`.
 * @returns The Git folder it names, or null when the line is missing.
 */
export const gitdirOf = (text: string): string | null => /^gitdir:\s*(.+?)\s*$/m.exec(text)?.[1] ?? null

/** How `findRepository` reaches the file system. */
export type GitReader = {
  kindOf: (path: string) => Promise<'file' | 'dir' | null>
  read: (path: string) => Promise<string | null>
}

/**
 * The checkout holding `cwd` and the GitHub repository of its `origin`. The
 * root is the folder holding `.git`: a linked worktree's own root, never its
 * main checkout, whose config is read through the worktree's `commondir`.
 * @param reader - Reads files and tells files from folders.
 * @param cwd - The session's working folder.
 * @returns The checkout root and its lower-case `owner/repo`, each null when unknown.
 */
export const findRepository = async (reader: GitReader, cwd: string): Promise<{ root: string | null; repo: string | null }> => {
  for (let dir: string | null = normalizePath(cwd); dir !== null; dir = parentOf(dir)) {
    const dotGit = joinPath(dir, '.git')
    const kind = await reader.kindOf(dotGit)
    if (kind === null) continue
    let gitDir = dotGit
    if (kind === 'file') {
      const target = gitdirOf((await reader.read(dotGit)) ?? '')
      if (target === null) return { root: dir, repo: null }
      gitDir = joinPath(dir, target)
    }
    const common = ((await reader.read(joinPath(gitDir, 'commondir'))) ?? '').trim()
    const commonDir = common === '' ? gitDir : joinPath(gitDir, common)
    const origin = originOfConfig((await reader.read(joinPath(commonDir, 'config'))) ?? '')
    return { root: dir, repo: origin === null ? null : repoOfRemote(origin) }
  }
  return { root: null, repo: null }
}

/**
 * Old names of transferred repositories and their current names, in lower
 * case, as `.agents/repository-aliases.json` lists them, so a checkout whose
 * origin still names the old owner finds the same catalog.
 */
const transferredRepos: Readonly<Record<string, string>> = {
  'wbld4a/agent-context': 'wbl-org/agent-context',
}

/**
 * The catalog file of a repository under `catalog/`.
 * @param repo - The repository's `owner/repo`.
 * @returns Its file name, `owner__repo.json` in lower case, under the
 * repository's current name when it was transferred.
 */
export const catalogFileOf = (repo: string): string => {
  const name = repo.toLowerCase()
  return `${(transferredRepos[name] ?? name).replace('/', '__')}.json`
}

/**
 * The `discovered` rules of a catalog body: lists of glob patterns under
 * `hide` and `confirm`. A malformed value is reported and its invalid
 * patterns are left out, so a bad catalog never hides the whole pane.
 * @param body - The parsed catalog file.
 * @param label - The file's name in error messages.
 * @param errors - The list the problems found are added to.
 * @returns The valid `hide` and `confirm` patterns, trimmed.
 */
const rulesOf = (body: unknown, label: string, errors: string[]): Rules => {
  const raw = Array.isArray(body) ? undefined : (body as { discovered?: unknown } | null)?.discovered
  if (raw === undefined) return { hide: [], confirm: [] }
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
    errors.push(`${label}: "discovered" must be an object with "hide" and "confirm" lists`)
    return { hide: [], confirm: [] }
  }
  const listOf = (key: keyof Rules): string[] => {
    const value = (raw as Record<string, unknown>)[key]
    if (value === undefined) return []
    const patterns = Array.isArray(value) ? value.filter((one): one is string => typeof one === 'string' && one.trim() !== '') : []
    if (!Array.isArray(value) || patterns.length !== value.length) errors.push(`${label}: discovered.${key} must be a list of glob patterns`)
    return patterns.map(one => one.trim())
  }
  return { hide: listOf('hide'), confirm: listOf('confirm') }
}

/**
 * The scripts of a catalog file, `{ "scripts": [...] }` or a bare list. An
 * invalid entry is reported in `errors` and left out, never run. A repository
 * entry always asks for a confirmation, whatever its `confirm` says: only a
 * curated catalog entry may run without one. Only a catalog of this mod sets
 * `discovered` rules; a repository file's `discovered` key is ignored.
 * @param text - The file's content.
 * @param source - Where the file comes from; only `catalog` entries may skip the confirmation, and only `catalog` files set rules.
 * @param label - The file's name in error messages.
 * @returns The valid entries, the problems found, and the rules of a catalog's `discovered` object.
 */
export const parseScripts = (text: string, source: Source, label: string): { scripts: Script[]; errors: string[]; rules: Rules } => {
  let body: unknown
  try {
    body = JSON.parse(text)
  } catch {
    return { scripts: [], errors: [`${label}: not valid JSON`], rules: { hide: [], confirm: [] } }
  }
  const errors: string[] = []
  const rules = source === 'catalog' ? rulesOf(body, label, errors) : { hide: [], confirm: [] }
  const list = Array.isArray(body) ? body : (body as { scripts?: unknown } | null)?.scripts
  if (!Array.isArray(list)) return { scripts: [], errors: [`${label}: no "scripts" list`, ...errors], rules }
  const scripts: Script[] = []
  list.forEach((raw: unknown, index) => {
    const one = (typeof raw === 'object' && raw !== null ? raw : {}) as Record<string, unknown>
    const name = typeof one.name === 'string' ? one.name.trim() : ''
    const command = typeof one.command === 'string' ? one.command.trim() : ''
    const where = `${label}: ${name === '' ? `entry ${index + 1}` : name}`
    const cwd = typeof one.cwd === 'string' ? one.cwd.trim() : ''
    const kind: Kind | null =
      one.kind === 'required' || one.kind === 'server' ? one.kind : one.kind === undefined || one.kind === 'task' ? 'task' : null
    let problem: string | null = null
    if (name === '' || command === '') problem = 'needs a name and a command'
    else if (/[\r\n]/.test(command)) problem = 'the command must be one line'
    else if (isAbsolute(cwd) || /^[A-Za-z]:/.test(cwd) || slashed(cwd).split('/').includes('..')) problem = 'cwd must stay inside the checkout'
    else if (kind === null) problem = 'kind must be "required", "server" or "task"'
    else if (scripts.some(other => other.name === name)) problem = 'listed twice'
    if (problem !== null || kind === null) {
      errors.push(`${where}: ${problem ?? 'invalid'}`)
      return
    }
    const description = typeof one.description === 'string' ? one.description.trim() : ''
    scripts.push({
      name,
      command,
      cwd: normalizePath(cwd),
      kind,
      ...(description === '' ? {} : { description }),
      confirm: source !== 'catalog' || one.confirm === true,
      source,
    })
  })
  return { scripts, errors, rules }
}

/**
 * The curated entries with the repository's own: a repository entry replaces
 * the curated one of its name and always asks for a confirmation, since its
 * command comes from the repository.
 * @param curated - The entries of the mod's catalog.
 * @param repo - The entries of the repository's `.claude/scripts.json`.
 * @returns The curated order, then the repository's new entries.
 */
export const mergeScripts = (curated: Script[], repo: Script[]): Script[] => {
  const own = new Map(repo.map(script => [script.name, script]))
  const names = new Set(curated.map(script => script.name))
  return [
    ...curated.map(script => {
      const replaced = own.get(script.name)
      return replaced === undefined ? script : { ...replaced, confirm: true }
    }),
    ...repo.filter(script => !names.has(script.name)),
  ]
}

/**
 * Whether a glob pattern matches a discovered script's name, ignoring case:
 * `*` and `?` stay within one folder, `**` crosses folders.
 * @param pattern - A pattern such as `scripts/publish_*.py` or `setup/**`.
 * @param name - The name discovery gives: a file path relative to the checkout root, or a `package.json` script name.
 * @returns True when the whole name matches.
 */
export const matchesGlob = (pattern: string, name: string): boolean => {
  const source = slashed(pattern.trim())
    .split(/(\*\*\/?|\*|\?)/)
    .map(part =>
      part === '**/' ? '(?:.*/)?' : part === '**' ? '.*' : part === '*' ? '[^/]*' : part === '?' ? '[^/]' : part.replace(/[.+^${}()|[\]\\]/g, '\\$&'),
    )
    .join('')
  return new RegExp(`^${source}$`, 'i').test(slashed(name))
}

/**
 * The discovered scripts once a catalog's rules apply: a name that a `hide`
 * pattern matches is left out, so it can be neither listed nor started by
 * name, and one that a `confirm` pattern matches asks before it runs.
 * @param discovered - The scripts discovery found.
 * @param rules - The catalog's patterns; `hide` wins over `confirm`.
 * @returns The scripts kept, in their order.
 */
export const applyRules = (discovered: Script[], rules: Rules): Script[] =>
  discovered
    .filter(script => !rules.hide.some(pattern => matchesGlob(pattern, script.name)))
    .map(script => (rules.confirm.some(pattern => matchesGlob(pattern, script.name)) ? { ...script, confirm: true } : script))

/**
 * The first of `names` that no other command holds.
 * @param existing - The session's commands.
 * @param names - The candidate names, in order of preference.
 * @param plugin - This plugin's name: a command it registered itself, before a reload, does not count.
 * @returns The free name, or null when every one is taken.
 */
export const pickCommand = (existing: { name: string; plugin?: string }[], names: string[], plugin: string): string | null =>
  names.find(name => !existing.some(command => command.name === name && command.plugin !== plugin)) ?? null

const SERVER_WORDS = new Set(['dev', 'start', 'serve', 'server', 'watch'])
const TASK_WORDS = new Set(['test', 'tests', 'build', 'lint', 'check', 'format', 'ports', 'stop'])
const RISKY = /^(deploy|install|uninstall|reset|drop|publish|release|push|migrat|apply|delete|clean|destroy|seed|prune|wipe)/

const wordsOf = (name: string): string[] => name.toLowerCase().split(/[^a-z0-9]+/).filter(word => word !== '')

/**
 * Whether a script's name suggests an action to confirm first: a deploy, an install, a reset, a migration.
 * @param name - The script's name.
 * @returns True when one of its words starts with a risky verb.
 */
export const isRiskyName = (name: string): boolean => wordsOf(name).some(word => RISKY.test(word))

/**
 * A discovered script's kind, guessed from its name.
 * @param name - The script's name.
 * @returns `server` for `dev`, `start`, `serve` or `watch` without a task word or a risky word, `task` otherwise.
 */
export const kindOfName = (name: string): Kind => {
  const words = wordsOf(name)
  const isServer = words.some(word => SERVER_WORDS.has(word))
  return isServer && !isRiskyName(name) && !words.some(word => TASK_WORDS.has(word)) ? 'server' : 'task'
}

/** PowerShell closes a single-quoted string on the typographic quotes too, so each of them is doubled like `'`. */
const psQuoted = (text: string): string => `'${text.replace(/['‘’‚‛]/g, '$&$&')}'`

/** A word as PowerShell reads it: bare when it is plain, single-quoted otherwise. */
const argOf = (word: string): string => (/^[A-Za-z0-9_.\\/:-]+$/.test(word) && !word.startsWith('-') ? word : psQuoted(word))

/**
 * The command that runs a `.ps1`, `.cmd` or `.py` file. A Python script runs
 * without `-I`: isolated mode drops the script's folder from `sys.path`, which
 * breaks scripts importing their siblings.
 * @param relative - The file, relative to the checkout root.
 * @returns One PowerShell line that runs it from the checkout root.
 */
export const fileCommand = (relative: string): string => {
  if (/\.py$/i.test(relative)) return `python ${argOf(slashed(relative))}`
  const path = relative.replace(/\//g, '\\')
  return /\.ps1$/i.test(path) ? `powershell -NoProfile -ExecutionPolicy Bypass -File ${argOf(`.\\${path}`)}` : `cmd /c ${argOf(path)}`
}

/**
 * Whether a file name is a Python script discovery may offer.
 * @param name - A file name without its folder.
 * @returns True for a `.py` file that is not a `test_` module.
 */
export const isPythonScript = (name: string): boolean => /\.py$/i.test(name) && !/^test_/i.test(name)

/**
 * Whether Python source runs something when started as a script.
 * @param source - The file's content.
 * @returns True when it has a top-level `if __name__ == "__main__":`.
 */
export const hasMainEntry = (source: string): boolean => /^if\s+__name__\s*==\s*(['"])__main__\1\s*:/m.test(source)

/**
 * What discovery reads in the checkout: package.json's scripts, the file names
 * at the root and in `scripts/`, the `scripts/*.py` files with an entry point,
 * and the files under `setup/`, all relative to the checkout root.
 */
export type Found = {
  packageScripts: Record<string, string> | null
  rootFiles: string[]
  scriptFiles: string[]
  pythonFiles: string[]
  setupFiles: string[]
}

const sameCommand = (a: string, b: string): boolean =>
  a.trim().replace(/\s+/g, ' ').toLowerCase() === b.trim().replace(/\s+/g, ' ').toLowerCase()

/**
 * Whether a command runs a file given relative to the checkout root: its
 * first word naming a `.ps1`, `.cmd` or `.py` file, quotes and a leading `./`
 * aside, is that file. A file the command only passes as an argument does not count.
 * @param command - The catalog entry's command, run from the checkout root.
 * @param file - The discovered file, relative to the checkout root.
 * @returns True when the command runs that file.
 */
const runsFile = (command: string, file: string): boolean => {
  const words = slashed(command).match(/'[^']*'|"[^"]*"|\S+/g) ?? []
  const run = words.map(word => word.replace(/^['"]|['"]$/g, '')).find(word => /\.(ps1|cmd|py)$/i.test(word))
  return run !== undefined && run.replace(/^(\.\/)+/, '').toLowerCase() === file.toLowerCase()
}

/**
 * The package.json scripts (`npm run <name>`), the `.ps1` and `.cmd` files at
 * the root and in `scripts/`, the `scripts/*.py` entry scripts and the `.ps1`
 * files under `setup/` that no known entry names or runs. A file a root-folder
 * entry runs, even with arguments, counts as known.
 * @param found - What the checkout holds; `pythonFiles` are already the entry scripts.
 * @param known - The catalog and repository entries.
 * @returns The scripts the entries miss: package scripts first, then files by folder.
 */
export const discoverScripts = (found: Found, known: Script[]): Script[] => {
  const isKnown = (script: Script, file: string | null): boolean =>
    known.some(
      one =>
        one.name === script.name ||
        (one.cwd === '' && (sameCommand(one.command, script.command) || (file !== null && runsFile(one.command, file)))),
    )
  const make = (name: string, command: string, description: string): Script => ({
    name,
    command,
    cwd: '',
    kind: kindOfName(name),
    description,
    confirm: true,
    source: 'discovered',
  })
  const npm = Object.entries(found.packageScripts ?? {}).map(([name, body]) => ({
    script: make(name, `npm run ${argOf(name)}`, body),
    file: null,
  }))
  const isRunnable = (file: string): boolean => /\.(ps1|cmd)$/i.test(file)
  const files = [
    ...found.rootFiles.filter(isRunnable).sort(),
    ...[...found.scriptFiles.filter(isRunnable), ...found.pythonFiles].sort(),
    ...found.setupFiles.filter(file => /\.ps1$/i.test(file)).sort(),
  ].map(file => ({ script: make(file, fileCommand(file), file), file }))
  return [...npm, ...files].filter(one => !isKnown(one.script, one.file)).map(one => one.script)
}

/**
 * Whether a press runs the script now or first asks the person. A script that
 * does not come from the mod's catalog always asks, whatever its `confirm` says.
 * @param script - The script pressed or named.
 * @param isConfirmed - Whether the person already pressed Run in the confirmation.
 * @returns `ask` for a script to confirm that is not confirmed yet, `run` otherwise.
 */
export const launchStep = (script: Script, isConfirmed: boolean): 'ask' | 'run' =>
  (script.confirm || script.source !== 'catalog') && !isConfirmed ? 'ask' : 'run'

/**
 * Whether the Terminal tool can type the command.
 * @param command - The script's command.
 * @returns True for one line of printable ASCII.
 */
export const isTerminalSafe = (command: string): boolean => /^[\x20-\x7e]+$/.test(command)

/**
 * The folder a script runs in.
 * @param root - The checkout root, or the session's folder outside a checkout.
 * @param cwd - The script's folder relative to it; empty for the root itself.
 * @returns The normalized folder.
 */
export const folderOf = (root: string, cwd: string): string => (cwd === '' ? normalizePath(root) : joinPath(root, cwd))

/**
 * The line the person pastes to run a script by hand.
 * @param folder - The folder the script runs in.
 * @param command - The script's command.
 * @returns A PowerShell line that enters the folder, then runs the command.
 */
export const copyText = (folder: string, command: string): string => `Set-Location -LiteralPath ${psQuoted(nativePath(folder))}; ${command}`

/**
 * The tab a `run_in_terminal` answer opened.
 * @param text - The tool's answer, which starts with its JSON.
 * @returns Its `tab_id`, or null when the answer has none.
 */
export const parseTabId = (text: string): string | null => /"tab_id"\s*:\s*"([^"]+)"/.exec(text)?.[1] ?? null

/**
 * The tabs of a `list_terminal_tabs` answer.
 * @param text - The tool's answer, holding a JSON list.
 * @returns Each tab with whether it runs a command (null when unknown), or null when the answer is no list.
 */
export const parseTabs = (text: string): { tabId: string; isRunning: boolean | null }[] | null => {
  const start = text.indexOf('[')
  if (start < 0) return null
  try {
    const rows = JSON.parse(text.slice(start, text.lastIndexOf(']') + 1)) as unknown
    if (!Array.isArray(rows)) return null
    return (rows as { tab_id?: unknown; is_running_command?: unknown }[])
      .filter(row => typeof row.tab_id === 'string')
      .map(row => ({ tabId: row.tab_id as string, isRunning: typeof row.is_running_command === 'boolean' ? row.is_running_command : null }))
  } catch {
    return null
  }
}

/**
 * The tabs kept after a listing.
 * @param tabs - Script name to its last Terminal tab.
 * @param listed - The tabs the Terminal tool lists now.
 * @returns The tabs still open; an unknown running state keeps the last one.
 */
export const syncTabs = (tabs: Record<string, TabInfo>, listed: { tabId: string; isRunning: boolean | null }[]): Record<string, TabInfo> => {
  const next: Record<string, TabInfo> = {}
  for (const [name, tab] of Object.entries(tabs)) {
    const row = listed.find(one => one.tabId === tab.tabId)
    if (row !== undefined) next[name] = { tabId: tab.tabId, isRunning: row.isRunning ?? tab.isRunning }
  }
  return next
}

/**
 * The script of a name, catalog entries first, then discovered ones.
 * @param catalog - The scripts as last read.
 * @param name - The name asked for; an exact match wins over one ignoring case.
 * @returns The script, or null when no entry has that name.
 */
export const findScript = (catalog: Catalog, name: string): Script | null => {
  const all = [...catalog.scripts, ...catalog.discovered]
  const wanted = name.trim()
  return all.find(script => script.name === wanted) ?? all.find(script => script.name.toLowerCase() === wanted.toLowerCase()) ?? null
}

/**
 * The scripts whose name, command or description holds the filter, ignoring case.
 * @param scripts - The scripts to filter.
 * @param filter - The text typed; empty keeps every script.
 * @returns The matching scripts, in their order.
 */
export const filterScripts = (scripts: Script[], filter: string): Script[] => {
  const wanted = filter.trim().toLowerCase()
  if (wanted === '') return scripts
  return scripts.filter(script => `${script.name} ${script.command} ${script.description ?? ''}`.toLowerCase().includes(wanted))
}

/**
 * The catalog as Markdown for the model: each script with its command, folder, state and confirmation.
 * @param catalog - The scripts as last read.
 * @param tabs - Script name to its Terminal tab, for the running state.
 * @param command - The slash command the mod registered, or null when it holds none.
 * @returns The Markdown text.
 */
export const catalogText = (catalog: Catalog, tabs: Record<string, TabInfo>, command: string | null): string => {
  const line = (script: Script): string => {
    const notes = [
      script.cwd === '' ? null : `in ${script.cwd}`,
      script.confirm ? 'asks confirmation' : null,
      tabs[script.name]?.isRunning === true ? 'running' : null,
      script.source === 'repo' ? 'from .claude/scripts.json' : null,
    ].filter(note => note !== null)
    const about = script.description === undefined || script.source === 'discovered' ? '' : ` — ${script.description}`
    return `- \`${script.name}\`: \`${script.command}\`${about}${notes.length === 0 ? '' : ` (${notes.join(', ')})`}`
  }
  const where = catalog.root ?? catalog.cwd
  const lines = [`Scripts of ${catalog.repo ?? 'this folder'} in ${nativePath(where)}:`]
  for (const [kind, title] of [
    ['required', 'Required setup'],
    ['server', 'Servers'],
    ['task', 'Tasks'],
  ] as const) {
    const scripts = catalog.scripts.filter(script => script.kind === kind)
    if (scripts.length > 0) lines.push('', `## ${title}`, ...scripts.map(line))
  }
  if (catalog.scripts.length === 0) lines.push('', 'No catalog entry for this repository.')
  if (catalog.discovered.length > 0) lines.push('', `## Other scripts found (${catalog.discovered.length})`, ...catalog.discovered.map(line))
  if (catalog.errors.length > 0) lines.push('', '## Catalog errors', ...catalog.errors.map(error => `- ${error}`))
  const how = command === null ? 'the Scripts pane' : `the Scripts pane or with /${command} <name>`
  lines.push('', `The person starts them from ${how}; each runs in its own Terminal tab in this folder.`)
  return lines.join('\n')
}
