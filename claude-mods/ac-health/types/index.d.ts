/** A check's verdict, as `scripts/agent_context_health.py` reports it; `unknown` means the check could not run. */
export type Status = 'ok' | 'warn' | 'error' | 'unknown'

/** One section of the report: its verdict, a one-line summary, and the check's own details. */
export type HealthSection = { status: Status; summary: string } & Record<string, unknown>

/** The `--json` output of `scripts/agent_context_health.py`. */
export type HealthReport = {
  schemaVersion: number
  generatedAt: string
  repository: string
  status: Status
  sections: Record<string, HealthSection>
}

/** What the pane shows: the last report, or why there is none, and whether a check runs now. */
export type HealthView = {
  phase: 'idle' | 'loading' | 'ready' | 'failed'
  report: HealthReport | null
  error: string | null
  /** The Agent Context checkout the script ran in. */
  root: string | null
  /** When the running check started, in milliseconds since the epoch; null when none runs. */
  startedAt: number | null
}

declare module 'claude-code' {
  interface PluginState {
    'ac-health': {
      view: Shaped<HealthView>
    }
  }
}
