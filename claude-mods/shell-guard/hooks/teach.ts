import { FINDINGS, type Report } from './rules'

/** How many times each `common-problems/` entry fired, by entry file name. */
export type Counts = Record<string, number>

/** Entries whose correction never changes what the command means, so the guard runs the corrected command instead of refusing. */
export const REWRITABLE: ReadonlySet<string> = new Set([
  'windows-python3-store-alias.md',
  'stderr-merged-into-json-output.md',
  'python-piped-output-cp1252.md',
])

/**
 * Pitfalls the lesson teaches without a rule, because the client already refuses the command by itself: a guard refusal would
 * only replace one refusal with another. Each maps its entry to its lesson line.
 */
export const NOTICES: Readonly<Record<string, string>> = {
  'claude-code-foreground-sleep-blocked.md':
    'The Claude Code Bash tool blocks a foreground `sleep` and a `sleep` followed by a poll. Start a long command with `run_in_background` and wait for its notification, or for a stream of events use Monitor with `command`, `description` and `timeout_ms` (e.g. `{"command":"tail -f app.log | grep --line-buffered ERROR","description":"Watch errors","timeout_ms":300000}`). For a single condition use an until-loop in background Bash.',
}

/**
 * Seed refusals per entry, so the first lesson already names the rules that fire most;
 * a notice's count is its client refusals over a shorter window, since the guard never counts them, so it ranks
 * the notice no higher than its rate over the whole seeded period would.
 */
export const SEED: Counts = {
  'agent-bash-tool-rejects-valid-heredoc.md': 140,
  'stderr-merged-into-json-output.md': 86,
  'claude-code-foreground-sleep-blocked.md': 33,
  'large-file-printed-through-a-shell.md': 283,
  'windows-python3-store-alias.md': 2,
}

/** The most entries the session-start lesson names: the five seeded ones, and a sixth once its counts rank it among them. */
export const LESSON_SIZE = 6

/**
 * The command to run in place of a refusal.
 * @param report - The guard's report.
 * @returns The corrected command when every finding has a meaning-preserving fix, else undefined.
 */
export const rewritable = (report: Report): string | undefined =>
  report.fixed !== undefined && report.findings.length > 0 && report.findings.every(f => REWRITABLE.has(f.entry)) ? report.fixed : undefined

/**
 * Adds one to each entry that fired.
 * @param counts - The stored counts, or anything unreadable.
 * @param report - The guard's report.
 * @returns The new counts.
 */
export const bump = (counts: unknown, report: Report): Counts => {
  const next: Counts = {}
  if (typeof counts === 'object' && counts !== null) {
    for (const [entry, value] of Object.entries(counts)) if (typeof value === 'number' && Number.isFinite(value)) next[entry] = value
  }
  for (const { entry } of report.findings) next[entry] = (next[entry] ?? 0) + 1
  return next
}

/**
 * The rules and notices to know before the first command, most frequent first.
 * @param counts - The stored counts, or anything unreadable.
 * @returns One context block, or undefined when no rule or notice is known.
 */
export const lesson = (counts: unknown): string | undefined => {
  const merged = bump(counts, { findings: [] })
  for (const [entry, seed] of Object.entries(SEED)) merged[entry] = Math.max(merged[entry] ?? 0, seed)
  const why = new Map([
    ...Object.values(FINDINGS).map((f): [string, string] => [f.entry, f.advice ? `${f.why} ${f.advice}` : f.why]),
    ...Object.entries(NOTICES),
  ])
  const top = Object.entries(merged)
    .filter(([entry]) => why.has(entry))
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .slice(0, LESSON_SIZE)
  if (top.length === 0) return undefined
  return [
    'shell-guard: the shell pitfalls agents hit most often here. Avoid them from the first command:',
    ...top.map(([entry]) => `- ${why.get(entry)} (common-problems/${entry})`),
  ].join('\n')
}
