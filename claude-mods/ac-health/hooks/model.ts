import type { HealthReport, HealthSection, Status } from '../types'

/** The health script, relative to an Agent Context checkout. */
export const SCRIPT = 'scripts/agent_context_health.py'

/** The sections in display order, with their titles; a section the script adds later shows after them under its key. */
export const SECTIONS: readonly (readonly [string, string])[] = [
  ['skillSync', 'Skill sync'],
  ['actions', 'GitHub Actions'],
  ['release', 'Release'],
  ['instructionBudget', 'Instruction budget'],
  ['gates', 'Running gates'],
  ['fullChecks', 'Full checks'],
  ['repositoryContexts', 'Repository contexts'],
  ['followUps', 'Follow-ups'],
  ['shellGuard', 'Shell guard'],
  ['deliveryScorecard', 'Delivery scorecard'],
  ['mods', 'Claude Code mods'],
  ['leases', 'Session leases'],
]

const STATUSES: readonly Status[] = ['ok', 'warn', 'error', 'unknown']

/** The colour and mark of each verdict. */
export const LOOKS: Record<Status, { color: 'success' | 'warning' | 'error' | 'inactive'; mark: string }> = {
  ok: { color: 'success', mark: '✓' },
  warn: { color: 'warning', mark: '!' },
  error: { color: 'error', mark: '✗' },
  unknown: { color: 'inactive', mark: '?' },
}

/** How many detail lines a section shows under its summary. */
const DETAIL_LINES = 5

/**
 * A path with forward slashes and no trailing slash, so Windows and POSIX paths compare alike.
 * @param path - A native or forward-slash path.
 * @returns The normalized path.
 */
export const normalizePath = (path: string): string => {
  const slashed = path.replace(/\\/g, '/')
  return slashed.length > 1 && !/^[A-Za-z]:\/$/.test(slashed) ? slashed.replace(/\/+$/, '') : slashed
}

/**
 * The folder holding `path`, or null at a root.
 * @param path - A normalized path.
 * @returns The parent folder.
 */
export const parentOf = (path: string): string | null => {
  const cut = path.lastIndexOf('/')
  if (cut <= 0 || /^[A-Za-z]:\/?$/.test(path)) return null
  const parent = path.slice(0, cut)
  return /^[A-Za-z]:$/.test(parent) ? `${parent}/` : parent
}

/**
 * Joins a folder and a relative path with one slash.
 * @param folder - A normalized folder.
 * @param relative - A forward-slash relative path.
 * @returns The joined path.
 */
export const joinPath = (folder: string, relative: string): string => `${folder.replace(/\/+$/, '')}/${relative}`

/**
 * The path compared without case on a Windows drive, where the file system ignores it.
 * @param path - A normalized path.
 * @returns The path to compare.
 */
const comparable = (path: string): string => (/^[A-Za-z]:/.test(path) ? path.toLowerCase() : path)

/**
 * Whether `folder` is a Git worktree of the checkout at `root`: its `.git`
 * file points into `<root>/.git/worktrees/`, and that entry's `gitdir` file
 * points back to `<folder>/.git`, so a hand-made `.git` file is not enough.
 * A relative path in either file is not recognized.
 * @param read - Reads a file's text; it throws when the file is missing.
 * @param folder - A normalized folder.
 * @param root - The normalized checkout root.
 * @returns True for a worktree of that checkout.
 */
const isWorktreeOf = async (read: (path: string) => Promise<string>, folder: string, root: string): Promise<boolean> => {
  try {
    const gitdir = /^gitdir:\s*(.+?)\s*$/m.exec(await read(joinPath(folder, '.git')))?.[1]
    if (gitdir === undefined || gitdir.split(/[\\/]/).includes('..')) return false
    const entry = normalizePath(gitdir)
    if (!comparable(entry).startsWith(comparable(joinPath(root, '.git/worktrees/')))) return false
    const back = (await read(joinPath(entry, 'gitdir'))).trim()
    return comparable(normalizePath(back)) === comparable(joinPath(folder, '.git'))
  } catch {
    return false
  }
}

/**
 * The Agent Context checkout to run the health script in: the one the local
 * setup recorded in `~/.agents/agent-context.setup-state.json`
 * (`repositoryPath`). The nearest folder at or above the session's that holds
 * the script wins when it is a worktree of that checkout, so a worktree runs
 * its own version; an unrelated clone above the session never runs. Without a
 * record, or when the recorded checkout lacks the script, nothing runs.
 * @param exists - Whether a file exists.
 * @param read - Reads a file's text; it throws when the file is missing.
 * @param cwd - The session's working folder, normalized.
 * @param setupState - The setup-state file's text, or null when absent.
 * @returns The checkout root, or null when no recorded checkout holds the script.
 */
export const findCheckout = async (
  exists: (path: string) => Promise<boolean>,
  read: (path: string) => Promise<string>,
  cwd: string,
  setupState: string | null,
): Promise<string | null> => {
  let recorded: unknown
  try {
    recorded = (JSON.parse(setupState ?? 'null') as { repositoryPath?: unknown } | null)?.repositoryPath
  } catch {
    // An unreadable record is the same as none.
  }
  if (typeof recorded !== 'string' || recorded === '') return null
  const root = normalizePath(recorded)
  if (!(await exists(joinPath(root, SCRIPT)))) return null
  for (let folder: string | null = cwd; folder !== null; folder = parentOf(folder)) {
    if (await exists(joinPath(folder, SCRIPT))) return (await isWorktreeOf(read, folder, root)) ? folder : root
  }
  return root
}

const isStatus = (value: unknown): value is Status => typeof value === 'string' && (STATUSES as readonly string[]).includes(value)

/**
 * Reads the script's `--json` output; anything else is refused rather than half drawn.
 * @param text - The script's standard output.
 * @returns The report, or null when the output is not a health report.
 */
export const parseReport = (text: string): HealthReport | null => {
  let value: unknown
  try {
    value = JSON.parse(text)
  } catch {
    return null
  }
  if (typeof value !== 'object' || value === null) return null
  const report = value as Partial<HealthReport>
  if (!isStatus(report.status) || typeof report.sections !== 'object' || report.sections === null) return null
  for (const item of Object.values(report.sections)) {
    if (typeof item !== 'object' || item === null || !isStatus(item.status) || typeof item.summary !== 'string') return null
  }
  return {
    schemaVersion: typeof report.schemaVersion === 'number' ? report.schemaVersion : 0,
    generatedAt: typeof report.generatedAt === 'string' ? report.generatedAt : '',
    repository: typeof report.repository === 'string' ? report.repository : '',
    status: report.status,
    sections: report.sections,
  }
}

/**
 * The report's sections in display order, known ones first.
 * @param report - A parsed report.
 * @returns Key, title and section of each.
 */
export const orderedSections = (report: HealthReport): { key: string; title: string; section: HealthSection }[] => {
  const known = SECTIONS.filter(([key]) => key in report.sections).map(([key, title]) => ({ key, title, section: report.sections[key]! }))
  const extra = Object.keys(report.sections)
    .filter(key => !SECTIONS.some(([known]) => known === key))
    .map(key => ({ key, title: key, section: report.sections[key]! }))
  return [...known, ...extra]
}

const strings = (value: unknown): string[] => (Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [])

const records = (value: unknown): Record<string, unknown>[] =>
  Array.isArray(value) ? value.filter((item): item is Record<string, unknown> => typeof item === 'object' && item !== null) : []

/**
 * What a full check in error left to look at: the checks that failed and its log.
 * @param section - The full-check section.
 * @returns Its detail lines, none unless the section is in error.
 */
const fullCheckLines = (section: HealthSection): string[] => {
  if (section.status !== 'error') return []
  const failed = strings(section.failed)
  return [
    ...(failed.length > 0 ? [`failed: ${failed.join(', ')}`] : []),
    ...(typeof section.log === 'string' ? [`log: ${section.log}`] : []),
  ]
}

/**
 * One line per repository context with errors or warnings, with its snapshot's age.
 * @param section - The repository-context section.
 * @returns Its detail lines.
 */
const contextLines = (section: HealthSection): string[] =>
  records(section.contexts)
    .filter(item => Number(item.errors) > 0 || Number(item.warnings) > 0)
    .map(item => {
      const age = typeof item.snapshotAgeDays === 'number' ? ` (snapshot ${item.snapshotAgeDays} days old)` : ''
      return `${String(item.repository)}: ${String(item.errors)} errors, ${String(item.warnings)} warnings${age}`
    })

/**
 * One live session lease: what it holds, which session holds it, and its note.
 * @param item - A lease of the `leases` section.
 * @returns Its detail line.
 */
const leaseLine = (item: Record<string, unknown>): string => {
  const note = typeof item.note === 'string' && item.note !== '' ? ` (${item.note})` : ''
  return `${String(item.kind)} ${String(item.name)}: ${String(item.session)}${note}`
}

/**
 * One mod Claude Code does not load as published: why, and the command that fixes it.
 * @param item - A mod of the `mods` section's `drift`.
 * @returns Its detail line.
 */
const modLine = (item: Record<string, unknown>): string => {
  const reason = typeof item.reason === 'string' && item.reason !== '' ? ` (${item.reason})` : ''
  return `${String(item.id)} ${String(item.state)}${reason}: ${String(item.fixWith)}`
}

/**
 * Why a check failed or could not run, which the script keeps out of the summary.
 * @param section - The section.
 * @returns Its problems; the pane wraps them instead of cutting them.
 */
export const problemLines = (section: HealthSection): string[] => strings(section.problems)

/**
 * The lines under a section's summary that say what to look at: the sync
 * errors, why jobs do not start, the running gate processes, what a full
 * check in error names, the out-of-date repository contexts, the open
 * follow-ups, the shell-guard rules that fire most, most frequent first,
 * the skills with the most runs in the delivery scorecard, the mods that are
 * not as published, and the live session leases; first, why a check failed.
 * At most five, with the rest counted, except for the mods: each of their
 * lines carries its fix, so all show.
 * @param key - The section's key.
 * @param section - The section.
 * @returns The detail lines.
 */
export const detailLines = (key: string, section: HealthSection): string[] => {
  let lines: string[] = []
  if (key === 'skillSync') lines = strings(section.errors)
  else if (key === 'actions') lines = typeof section.refusalReason === 'string' ? [section.refusalReason] : []
  else if (key === 'gates') lines = records(section.processes).map(item => `${String(item.pid)} ${String(item.script)}`)
  else if (key === 'fullChecks') lines = fullCheckLines(section)
  else if (key === 'repositoryContexts') lines = contextLines(section)
  else if (key === 'followUps') lines = records(section.open).map(item => `${String(item.ref)}: ${String(item.summary)}`)
  else if (key === 'shellGuard') lines = records(section.rules).map(item => `${String(item.count)}× ${String(item.entry)}`)
  else if (key === 'deliveryScorecard') lines = records(section.bySkill).map(item => `${String(item.key)}: ${String(item.runs)} runs, ${String(item.deliveries)} deliveries`)
  else if (key === 'mods') lines = records(section.drift).map(modLine)
  else if (key === 'leases') lines = records(section.leases).map(leaseLine)
  else if (key === 'instructionBudget' && typeof section.largest === 'string') lines = [`largest: ${section.largest}`]
  lines = [...problemLines(section), ...lines]
  if (key === 'mods' || lines.length <= DETAIL_LINES) return lines
  return [...lines.slice(0, DETAIL_LINES - 1), `… and ${lines.length - DETAIL_LINES + 1} more`]
}

/**
 * Why a run of the script gave no report, from its exit code and the end of its error output.
 * @param exitCode - The script's exit status.
 * @param stderr - Its standard error.
 * @returns One line for the pane.
 */
export const failureText = (exitCode: number, stderr: string): string => {
  const last = stderr.trim().split(/\r?\n/).pop()?.trim()
  return `The health script gave no report (exit ${exitCode})${last ? `: ${last}` : ''}`
}
