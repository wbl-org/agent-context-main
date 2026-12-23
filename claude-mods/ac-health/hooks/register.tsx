import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register, RenderNode } from 'claude-code'

import type { HealthView } from '../types'
import { LOOKS, SCRIPT, detailLines, failureText, findCheckout, joinPath, normalizePath, orderedSections, parseReport, problemLines } from './model'

const PANE = 'ac-health'
const TITLE = 'Agent Context health'
const COMMAND = 'ac-health'
// The script measures the instruction budget and may synchronize the evidence logs: allow it minutes, not seconds.
const TIMEOUT_MS = 300_000
const TIMEOUT_TEXT = `${TIMEOUT_MS / 60_000} minutes`
const IDLE: HealthView = { phase: 'idle', report: null, error: null, root: null, startedAt: null }

// Change the tag when HealthView changes: it declines what an earlier version stored, which outlives a reload.
const viewAtom = atom({ plugin: 'ac-health', key: 'view' } as const, IDLE, { shape: 'view-2' })

// Set while a press stores its loading view: a second press in that gap is ignored, as the stored view does not show the check yet.
let claiming = false
// When the check this instance runs started, or null. Unlike the stored view, a reload resets it, so a check cut off by one shows as interrupted.
let ownStart: number | null = null

const quietly = (work: () => Promise<unknown>): void => {
  void work().catch(() => undefined)
}

/**
 * Whether `path` exists; any failure reads as absent.
 * @param $ - The engine interface.
 * @param path - The file to look for.
 * @returns True when the file exists.
 */
const exists = async ($: EngineInterface, path: string): Promise<boolean> => {
  try {
    await $.fs.stat(path)
    return true
  } catch {
    return false
  }
}

/**
 * The local setup's record of the Agent Context checkout.
 * @param $ - The engine interface.
 * @returns The setup-state file's text, or null without one.
 */
const readSetupState = async ($: EngineInterface): Promise<string | null> => {
  const home = (await $.env.get('USERPROFILE')) || (await $.env.get('HOME'))
  if (!home) return null
  try {
    return await $.fs.read(joinPath(normalizePath(home), '.agents/agent-context.setup-state.json'))
  } catch {
    return null
  }
}

/**
 * Stores the loading view of a new check, unless a check already runs and
 * started less than the timeout ago. A check that has run for the timeout or
 * longer never ended. A loading view without a start time blocks nothing, on
 * purpose: it can never expire, so it would otherwise block every press.
 * @param $ - The engine interface.
 * @returns When the new check started, or null when none starts.
 */
const claim = async ($: EngineInterface): Promise<number | null> => {
  if (claiming) return null
  claiming = true
  try {
    const now = await $.clock.now()
    const current = await read($, viewAtom)
    if (current.phase === 'loading' && current.startedAt !== null && now - current.startedAt < TIMEOUT_MS) return null
    await update($, viewAtom, (view): HealthView => ({ ...view, phase: 'loading', error: null, startedAt: now }))
    return now
  } finally {
    claiming = false
  }
}

/**
 * Runs the health script once and stores its report, or why there is none.
 * A press while a check runs is ignored, unless that check started at least
 * the timeout ago or has no start time (see `claim`), and every way out
 * leaves the loading phase.
 * @param $ - The engine interface.
 */
const refresh = async ($: EngineInterface): Promise<void> => {
  const startedAt = await claim($)
  if (startedAt === null) return
  ownStart = startedAt
  let root: string | null = null
  try {
    root = await findCheckout(path => exists($, path), path => $.fs.read(path), normalizePath(await $.session.cwd()), await readSetupState($))
    if (root === null) {
      await update($, viewAtom, (view): HealthView => ({ ...view, phase: 'failed', error: `No Agent Context checkout holding ${SCRIPT} was found.`, root: null, startedAt: null }))
      return
    }
    const found = root
    const ran = await $.process.run(['python', joinPath(found, SCRIPT), '--json'], { cwd: found, timeoutMs: TIMEOUT_MS })
    const report = parseReport(ran.stdout)
    await update($, viewAtom, (): HealthView =>
      report === null
        ? { phase: 'failed', report: null, error: failureText(ran.exitCode, ran.stderr), root: found, startedAt: null }
        : { phase: 'ready', report, error: null, root: found, startedAt: null },
    )
  } catch (error) {
    const found = root
    const reason = found === null ? `The health check could not start: ${String(error)}` : `The health script could not run: ${String(error)}`
    await update($, viewAtom, (view): HealthView => ({ ...view, phase: 'failed', error: reason, root: found ?? view.root, startedAt: null }))
  } finally {
    if (ownStart === startedAt) ownStart = null
  }
}

/**
 * Whether the stored view is a check that this instance does not run, as one a reload cut off: it never ends.
 * @param view - The stored view.
 * @returns True when the view is loading for a check of an earlier instance.
 */
const isInterrupted = (view: HealthView): boolean => view.phase === 'loading' && view.startedAt !== ownStart

/**
 * Shows a check that an earlier instance left loading as interrupted.
 * @param $ - The engine interface.
 */
const settleInterrupted = async ($: EngineInterface): Promise<void> => {
  if (!isInterrupted(await read($, viewAtom))) return
  await update($, viewAtom, (view): HealthView =>
    isInterrupted(view) ? { ...view, phase: 'failed', error: 'The last health check was interrupted; press ↻ to run it again.', startedAt: null } : view,
  )
}

/**
 * The `/ac-health` command and the pane it opens: each check of
 * `scripts/agent_context_health.py` as one row, its verdict, summary and the
 * details to look at, with a refresh button. Read-only: the script reads
 * GitHub and the evidence store and writes nothing.
 * @param on - Adds a hook.
 */
export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    await $.command.register({ name: COMMAND, description: 'Show the Agent Context health: skill sync, Actions, release gap, budget, gates, full checks, repository contexts, follow-ups, shell-guard counts, delivery scorecard, mods, session leases' })
    await settleInterrupted($).catch(() => undefined)
    return next(e)
  })

  on('command.run', { command: COMMAND }, async $ => {
    const opened = await $.ui
      .open({ id: PANE, title: TITLE, focus: true })
      .then(result => result.isPlaced)
      .catch(() => false)
    quietly(() => refresh($))
    return {
      text: opened
        ? `Agent Context health pane opened; the check can take up to ${TIMEOUT_TEXT}.`
        : 'No surface shows panes here; run `python scripts/agent_context_health.py` in the Agent Context checkout instead.',
    }
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button } = $.ui.resolve(e)
    const view = await read($, viewAtom)
    const report = view.report
    const header = (
      <Box flexDirection="row" justifyContent="space-between" gap={1}>
        <Text wrap="truncate-end">
          {report === null ? (
            <Text bold>{TITLE}</Text>
          ) : (
            <Text bold color={LOOKS[report.status].color}>
              {LOOKS[report.status].mark} {report.status}
            </Text>
          )}
          <Text dimColor>{report === null ? '' : `  ${report.repository} · ${report.generatedAt}`}</Text>
        </Text>
        <Button key="refresh" label={view.phase === 'loading' ? 'Checking…' : '↻'} plain dimColor onPress={() => quietly(() => refresh($))} />
      </Box>
    )
    const body: RenderNode[] = [header]
    if (view.error !== null) body.push(<Text color="error">{view.error}</Text>)
    if (report === null && view.phase !== 'failed') {
      body.push(<Text dimColor>{view.phase === 'loading' ? `Running the health checks; this can take up to ${TIMEOUT_TEXT}…` : 'Press ↻ to run the health checks.'}</Text>)
    }
    for (const { key, title, section } of report === null ? [] : orderedSections(report)) {
      const look = LOOKS[section.status]
      body.push(
        <Box flexDirection="column">
          <Text wrap="wrap">
            <Text color={look.color}>{look.mark} </Text>
            <Text bold>{title}</Text>
            <Text> {section.summary}</Text>
          </Text>
          {detailLines(key, section).map(line => (
            <Text dimColor wrap={key === 'mods' || problemLines(section).includes(line) ? 'wrap' : 'truncate-end'}>
              {'   '}
              {line}
            </Text>
          ))}
        </Box>,
      )
    }
    return (
      <Box flexDirection="column" gap={1}>
        {body}
      </Box>
    )
  })
}
