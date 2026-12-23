/**
 * The time cap of background shell commands. Claude Code's own background limit cannot be relied on to end the
 * processes: on Windows a command it reports as stopped can keep running. GNU `timeout`, which Git Bash ships, stops
 * the command and every process it started; Windows `timeout.exe` only waits, so PowerShell has no equivalent.
 */

/** The environment variable that overrides the limit, in whole seconds. */
export const LIMIT_VARIABLE = 'SHELL_GUARD_BACKGROUND_TIMEOUT_S'

/** The limit when the variable is unset or invalid: 120 minutes, the longest limit a Claude Code background command accepts. */
export const DEFAULT_LIMIT_S = 7200

/** How long `timeout` waits after its TERM signal before it kills the command. */
const KILL_AFTER_S = 30

/**
 * Reads the limit.
 * @param value - The value of {@link LIMIT_VARIABLE}, if set.
 * @returns The limit in seconds: the value when it is a positive whole number, else {@link DEFAULT_LIMIT_S}.
 */
export const backgroundLimit = (value: string | undefined): number => {
  const text = (value ?? '').trim()
  if (!/^\d+$/.test(text)) return DEFAULT_LIMIT_S
  const seconds = Number(text)
  return seconds > 0 && Number.isSafeInteger(seconds) ? seconds : DEFAULT_LIMIT_S
}

/**
 * Quotes a text as one Bash word.
 * @param text - The text.
 * @returns The text between single quotes, each single quote written `'\''`.
 */
const quoted = (text: string): string => `'${text.replace(/'/g, `'\\''`)}'`

/** A command `capped` wrote: its limit, then the quoted command. */
const CAPPED = new RegExp(`^timeout -k ${KILL_AFTER_S} (\\d+) bash -c ('.*)$`, 's')

/**
 * Caps a Bash command. A command that already starts with its own `timeout` is capped too: the shorter limit wins.
 * A command in the form `capped` writes, with a limit from 1 to this one, is returned unchanged, so that capping its own
 * output again changes nothing: auto mode refuses a call whose input a hook changed after its review. A limit of 0,
 * which GNU `timeout` reads as no limit, is capped.
 * @param command - The command to run.
 * @param limit - The limit in seconds.
 * @returns The command run by `bash -c` under `timeout`.
 */
export const capped = (command: string, limit: number): string => {
  const own = Number(CAPPED.exec(command)?.[1])
  return own >= 1 && own <= limit && uncapped(command) !== undefined ? command : `timeout -k ${KILL_AFTER_S} ${limit} bash -c ${quoted(command)}`
}

/**
 * Reads back the command that a capped one runs, so that permission rules, which do not look inside `bash -c`, judge
 * the command itself.
 * @param command - A command, capped or not.
 * @returns The command inside, when the command has exactly the form `capped` writes; else undefined.
 */
export const uncapped = (command: string): string | undefined => {
  const word = CAPPED.exec(command)?.[2]
  if (word === undefined) return undefined
  let text = ''
  for (let k = 0; k < word.length; ) {
    if (word.startsWith("\\'", k)) {
      text += "'"
      k += 2
      continue
    }
    if (word[k] !== "'") return undefined
    const end = word.indexOf("'", k + 1)
    if (end < 0) return undefined
    text += word.slice(k + 1, end)
    k = end + 1
  }
  return text
}

/** The refusal of a background PowerShell command; its opening words are those `scripts/claude_transcripts.py` counts as a shell-guard refusal. */
export const BACKGROUND_REFUSAL =
  'shell-guard refused this command: a background PowerShell command cannot be time-capped (Windows `timeout.exe` only waits), so it could run for hours. ' +
  'Run it with the Bash tool and `run_in_background`, which shell-guard caps with GNU `timeout`, for example ' +
  '`powershell -NoProfile -NonInteractive -File script.ps1`, or run it in the foreground.'
