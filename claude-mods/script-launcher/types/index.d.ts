/** A setup step the person must run once (`required`), a long-running script (a server, a watcher), or a one-shot task. */
export type Kind = 'required' | 'server' | 'task'

/** Where an entry comes from: the Agent Context catalog, the repository's `.claude/scripts.json`, or discovery. */
export type Source = 'catalog' | 'repo' | 'discovered'

/** One script the launcher can start. */
export type Script = {
  name: string
  /** One PowerShell line, run from `cwd`. */
  command: string
  /** The folder it runs in, relative to the checkout root; empty for the root itself. */
  cwd: string
  kind: Kind
  description?: string
  /** Whether a press must be confirmed before it runs. */
  confirm: boolean
  source: Source
}

/**
 * A catalog's rules for the scripts discovery finds: glob patterns of the
 * names to leave out (`hide`) and of those to confirm before they run (`confirm`).
 */
export type Rules = { hide: string[]; confirm: string[] }

/** The scripts of the session's checkout, as last read. */
export type Catalog = {
  /** The session's working folder. */
  cwd: string
  /** The checkout (or worktree) root holding it, or null outside a Git checkout. */
  root: string | null
  /** The GitHub `owner/repo` of its `origin`, in lower case, or null. */
  repo: string | null
  /** The catalog and repository entries, merged. */
  scripts: Script[]
  /** The package.json scripts and root, `scripts/` or `setup/` files the catalog does not list or hide. */
  discovered: Script[]
  errors: string[]
  loadedAt: number
}

/** The Terminal tab a script was last started in. */
export type TabInfo = { tabId: string; isRunning: boolean }

declare module 'claude-code' {
  interface PluginState {
    'script-launcher': {
      catalog: Catalog | null
      /** Script name -> its Terminal tab. */
      tabs: Record<string, TabInfo>
      /** The name of the script waiting for the person's confirmation, or null. */
      pending: string | null
      /** The filter of the All scripts section. */
      filter: string
      isAllOpen: boolean
      /** Whether the pane is open; while it is closed the band above the prompt offers it. */
      isPaneOpen: boolean
    }
  }
}
