/** The shell a command runs in. */
export type Shell = 'bash' | 'powershell'

/** What the guard knows about the machine that runs a command. */
export type Facts = {
  /** The session runs on Windows. */
  windows: boolean
  /** `PYTHONIOENCODING` or `PYTHONUTF8` already makes Python write UTF-8. */
  utf8: boolean
  /** The size in bytes of the files `printedFiles` named, when it could be read. */
  fileBytes?: Record<string, number>
  /** A `python3` outside the Microsoft Store alias is on the `PATH`, so the name works. */
  realPython3?: boolean
  /** For each worktree `removedWorktrees` named and that could be walked, the folder junctions and symbolic links inside it whose target lies outside it. */
  worktreeLinks?: Record<string, string[]>
  /** The worktrees whose walk stopped at its deadline, so that `worktreeLinks` may hold only some of their links. */
  worktreeCut?: string[]
}

/** One pitfall found in a command. */
export type Finding = {
  /** The file name of the `common-problems/` entry that documents the pitfall. */
  entry: string
  /** Why the command fails and what to do instead, in one sentence. */
  why: string
  /** The way out when no corrected command can be written. */
  advice?: string
}

/** The pitfalls of a command, and the corrected command when every one has a fix. */
export type Report = {
  findings: Finding[]
  fixed?: string
}

/** The comment that lets one command through unchanged. */
export const MARKER = '# shell-guard: allow'

/** Heredoc bodies longer than this many lines are refused. */
const HEREDOC_LINES = 20

/** Correction rounds before the guard stops looking for a corrected command. */
const ROUNDS = 12

/** A file at least this large is refused when printed whole: about 2000 tokens, under which a print costs less than a refusal's extra turn. */
export const LARGE_FILE_BYTES = 8000

/** Links listed by name in the advice of a refused `git worktree remove`. */
const WORKTREE_LINKS_SHOWN = 10

/** `sed -n` line ranges longer than this in total are refused. */
export const WIDE_PRINT_LINES = 150

/** The explicit Read `limit` the lesson teaches: about 97% of the 60-line pages of this repository's large files fit the byte budget. */
export const FIRST_READ_LINES = 60

type Edit = { start: number; end: number; text: string }

type Hit = Finding & { edits?: Edit[] }

type Word = { start: number; end: number; text: string }

/** A redirection: its descriptor prefix (`2`, `&`, `*` or none), its operator (`>`, `>>`, `>&`, `<<`...), and the word it applies to. */
type Redirect = { start: number; end: number; fd: string; op: string; target?: Word }

/** One command of a pipeline, ending at its pipe; `mergedPipe` marks a Bash `|&`, which pipes stderr too. */
type Stage = { words: Word[]; redirects: Redirect[]; start: number; end: number; mergedPipe: boolean }

/** A pipeline, with whether its group's output is captured (`$(...)`, backticks, PowerShell parentheses). */
type Statement = { stages: Stage[]; captured: boolean }

/** A heredoc whose terminator line was found: where its body starts and how many lines it holds. */
type Heredoc = { start: number; lines: number }

type Pending = { delimiter: string; strip: boolean }

type Parsed = { command: string; shell: Shell; facts: Facts; statements: Statement[]; heredocs: Heredoc[] }

/** Every pitfall the guard knows, by rule. */
export const FINDINGS: Record<'python3' | 'stderr' | 'heredoc' | 'encoding' | 'filePrint' | 'envDump' | 'worktreeLinks', Finding> = {
  python3: {
    entry: 'windows-python3-store-alias.md',
    why: '`python3` is the Microsoft Store alias on Windows and exits 49; call `python` or `py -3`.',
  },
  stderr: {
    entry: 'stderr-merged-into-json-output.md',
    why: 'Stderr merged into output that is parsed as JSON breaks the parse at the first warning; keep stderr out of that stream.',
  },
  heredoc: {
    entry: 'agent-bash-tool-rejects-valid-heredoc.md',
    why: `The agent Bash tool can reject a heredoc of more than ${HEREDOC_LINES} lines that Bash itself accepts.`,
    advice: 'Use the Write tool with `file_path` and `content` (Read an existing file first). For a literal `cat > file` heredoc, Write the destination directly; for an inline script, Write it to a scratch script file and run a short command such as `python script.py`. For commit/PR text, use `git commit -F msg.txt` or `gh pr create --body-file body.md`. For expansions, pipelines, multiple heredocs or other ambiguous forms, preserve the original shell semantics in a separate script instead of guessing a rewrite; do not retry a long heredoc.',
  },
  encoding: {
    entry: 'python-piped-output-cp1252.md',
    why: 'On Windows, Python writes cp1252 when its output is not a console and fails on other characters; set `PYTHONIOENCODING=utf-8` first.',
  },
  filePrint: {
    entry: 'large-file-printed-through-a-shell.md',
    why: `Printing a whole file of ${LARGE_FILE_BYTES} bytes or more (\`cat\`, \`Get-Content\`), or more than ${WIDE_PRINT_LINES} lines with \`sed -n\`, keeps it in the context for the rest of the session.`,
    advice: `Use Read with the absolute \`file_path\`, \`offset: 1\` and an explicit \`limit: ${FIRST_READ_LINES}\`, fewer for wide lines, then continue at the next offset the same way only if needed: a Read without \`limit\` past the page budget returns only its first page. For a targeted or whole-file scan, use a filter with bounded output or a subagent.`,
  },
  envDump: {
    entry: 'environment-dump-leaks-secrets.md',
    why: 'Dumping the whole environment or a `.env` file prints every secret value into the transcript.',
    advice: 'List variable names only (`env | cut -d= -f1`, `Get-ChildItem Env: | Select-Object Name`), or read one named key (`printenv NAME`, `$env:NAME`), and never print the values of secret-looking variables; check a `.env` file by key names (`cut -d= -f1 .env`) and never `cat` it.',
  },
  worktreeLinks: {
    entry: 'git-worktree-remove-follows-junction.md',
    why: 'On Windows, `git worktree remove` (with or without `--force`) follows a junction or symbolic link inside the worktree, such as a `node_modules` linked to the shared dependency store or the main checkout, and deletes the files of its target.',
    advice: 'Delete each link that points outside the worktree by itself first, check it is gone, then run the same `git worktree remove` again. Never delete a link recursively (`rm -r`, `Remove-Item -Recurse`, `rmdir /s`).',
  },
}

const PYTHON = /^(python(3(\.\d+)?)?|py)(\.exe)?$/i
const JSON_READERS = new Set(['jq', 'gojq', 'jaq', 'json_pp', 'convertfrom-json'])
const BASH_WRAPPERS = new Set(['command', 'env', 'exec', 'nice', 'nohup', 'sudo', 'time', 'timeout', 'xargs'])
/** The `timeout` flags that take a value in the next word. */
const TIMEOUT_VALUE_FLAG = /^(-[ks]|--(kill-after|signal))$/

/** Bash reserved words that can stand before the command of a statement. */
const BASH_KEYWORDS = new Set(['if', 'then', 'elif', 'else', 'while', 'until', 'do', '!'])

/** JSON readers that `-R` or `--raw-input` makes read raw lines instead. */
const RAW_READERS = /^(jq|gojq|jaq)$/
const RAW_INPUT = /(^|\s)(--raw-input|-[A-Za-z]*R[A-Za-z]*)(?=\s|$)/
/** A command that already chooses Python's output encoding. */
const UTF8_SET = /PYTHONIOENCODING|PYTHONUTF8|-X\s*utf8/i
/** A Python argument that asks for the version, which Python prints in ASCII. */
const VERSION_FLAG = /^(-VV?|--version)$/
/** A `py` launcher argument that picks the Python version (`-3`, `-3.12`, `-3.12-64`). */
const LAUNCHER_FLAG = /^-\d+(\.\d+)?(-\d+)?$/
/** Programs that print a whole file. */
const PRINTERS = new Set(['cat', 'type', 'get-content', 'gc'])
/** The `Get-Content` flags that leave the whole file printed; any other flag may bound it. */
const WHOLE_PRINT_FLAG = /^-(path|literalpath|raw|encoding)$/i
/** A `Get-Content` flag that takes a value. */
const VALUE_FLAG = /^-(path|literalpath|encoding)$/i
/** A word whose value the shell computes, so its file cannot be named here. */
const COMPUTED_WORD = /[$*?~`]/
/** `sed -n` line ranges, such as `96,106p;123,150p`. */
const SED_RANGES = /^\d+,\d+p(;\d+,\d+p)*;?$/

/**
 * Masks what a shell does not run as code, keeping every position: quoted text becomes `x`, comments and heredoc bodies become spaces, and line continuations become blanks.
 * @param command - The command as the tool received it.
 * @param shell - The shell that runs it.
 * @returns The masked view, as long as the command, the heredocs whose terminator line was found, and the text of each line comment.
 */
const mask = (command: string, shell: Shell): { view: string; heredocs: Heredoc[]; comments: string[] } => {
  const out = command.split('')
  const n = command.length
  const heredocs: Heredoc[] = []
  const comments: string[] = []
  const separators = shell === 'bash' ? /[\s;&|()<>]/ : /[\s;&|(){}]/
  const fill = (from: number, to: number, char: string, keepNewlines = false) => {
    for (let k = from; k < Math.min(to, n); k++) if (!keepNewlines || out[k] !== '\n') out[k] = char
  }
  const lineEnd = (from: number) => {
    const at = command.indexOf('\n', from)
    return at < 0 ? n : at
  }
  const isComment = (at: number) => at === 0 || separators.test(command.charAt(at - 1))
  const braced = (from: number) => {
    let depth = 1
    for (let k = from; k < n; k++) {
      if (command.charAt(k) === '{') depth++
      else if (command.charAt(k) === '}' && --depth === 0) return k + 1
    }
    return n
  }
  const heredocStart = (from: number, pending: Pending[]) => {
    const strip = command.charAt(from) === '-'
    let k = strip ? from + 1 : from
    while (command.charAt(k) === ' ' || command.charAt(k) === '\t') k++
    const word = /^(?:'([^'\n]*)'|"([^"\n]*)"|\\?([^\s;&|<>()'"`]+))/.exec(command.slice(k, k + 256))
    if (word) pending.push({ delimiter: word[1] ?? word[2] ?? word[3] ?? '', strip })
    return k
  }
  const heredocBodies = (from: number, docs: Pending[]) => {
    let at = from
    for (const { delimiter, strip } of docs) {
      let line = at
      let lines = 0
      let end = -1
      while (line < n) {
        const stop = lineEnd(line)
        const text = command.slice(line, stop).replace(/\r$/, '')
        if ((strip ? text.replace(/^\t+/, '') : text) === delimiter) {
          end = stop
          break
        }
        lines++
        line = stop + 1
      }
      if (end < 0) return from
      fill(at, end, ' ', true)
      heredocs.push({ start: at, lines })
      at = end + 1
    }
    return Math.min(at, n)
  }
  const bashQuoted = (at: number): number => {
    out[at] = 'x'
    let i = at + 1
    while (i < n) {
      const c = command.charAt(i)
      const next = command.charAt(i + 1)
      if (c === '"') {
        out[i] = 'x'
        return i + 1
      }
      if (c === '\\') {
        fill(i, i + 2, 'x')
        i += 2
      } else if (c === '$' && next === '(') {
        i = bash(i + 2, ')')
      } else if (c === '`') {
        i = bash(i + 1, '`')
      } else {
        out[i] = 'x'
        i++
      }
    }
    return n
  }
  const bash = (from: number, closer: string): number => {
    const pending: Pending[] = []
    let depth = 0
    let i = from
    while (i < n) {
      const c = command.charAt(i)
      const next = command.charAt(i + 1)
      if (c === closer && (closer === '`' || depth === 0)) return i + 1
      if (c === '\\' && next === '\r' && command.charAt(i + 2) === '\n') {
        fill(i, i + 3, ' ')
        i += 3
      } else if (c === '\\') {
        fill(i, i + 2, next === '\n' ? ' ' : 'x')
        i += 2
      } else if (c === "'") {
        const close = command.indexOf("'", i + 1)
        const end = close < 0 ? n : close + 1
        fill(i, end, 'x')
        i = end
      } else if (c === '$' && next === "'") {
        let k = i + 2
        while (k < n && command.charAt(k) !== "'") k += command.charAt(k) === '\\' ? 2 : 1
        fill(i, k + 1, 'x')
        i = k + 1
      } else if (c === '"') {
        i = bashQuoted(i)
      } else if (c === '$' && next === '{') {
        const end = braced(i + 2)
        fill(i, end, 'x')
        i = end
      } else if (c === '`') {
        i = bash(i + 1, '`')
      } else if (c === '#' && isComment(i)) {
        const end = lineEnd(i)
        comments.push(command.slice(i, end))
        fill(i, end, ' ')
        i = end
      } else if (command.startsWith('<<<', i)) {
        i += 3
      } else if (command.startsWith('<<', i)) {
        i = heredocStart(i + 2, pending)
      } else if (c === '\n' && pending.length > 0) {
        i = heredocBodies(i + 1, pending.splice(0))
      } else {
        if (c === '(') depth++
        else if (c === ')') depth = Math.max(0, depth - 1)
        i++
      }
    }
    return n
  }
  const powershellQuoted = (at: number): number => {
    out[at] = 'x'
    let i = at + 1
    while (i < n) {
      const c = command.charAt(i)
      const next = command.charAt(i + 1)
      if (c === '"' && next !== '"') {
        out[i] = 'x'
        return i + 1
      }
      if (c === '"' || c === '`') {
        fill(i, i + 2, 'x')
        i += 2
      } else if (c === '$' && next === '(') {
        i = powershell(i + 2, ')')
      } else {
        out[i] = 'x'
        i++
      }
    }
    return n
  }
  const powershell = (from: number, closer: string): number => {
    let depth = 0
    let i = from
    while (i < n) {
      const c = command.charAt(i)
      const next = command.charAt(i + 1)
      if (c === closer && depth === 0) return i + 1
      if (c === '`') {
        const end = command.startsWith('\r\n', i + 1) ? i + 3 : i + 2
        fill(i, end, next === '\n' || next === '\r' ? ' ' : 'x')
        i = end
      } else if (c === "'") {
        let k = i + 1
        while (k < n && !(command.charAt(k) === "'" && command.charAt(k + 1) !== "'")) k += command.charAt(k) === "'" ? 2 : 1
        fill(i, k + 1, 'x')
        i = k + 1
      } else if (c === '"') {
        i = powershellQuoted(i)
      } else if (c === '@' && (next === "'" || next === '"') && /^[ \t]*\r?\n/.test(command.slice(i + 2, i + 66))) {
        const close = command.indexOf(`\n${next}@`, i + 2)
        const end = close < 0 ? n : close + 3
        fill(i, end, 'x')
        i = end
      } else if (c === '<' && next === '#') {
        const close = command.indexOf('#>', i + 2)
        const end = close < 0 ? n : close + 2
        fill(i, end, ' ')
        i = end
      } else if (c === '#' && isComment(i)) {
        const end = lineEnd(i)
        comments.push(command.slice(i, end))
        fill(i, end, ' ')
        i = end
      } else if (c === '$' && next === '{') {
        const end = braced(i + 2)
        fill(i, end, 'x')
        i = end
      } else {
        if (c === '(') depth++
        else if (c === ')') depth = Math.max(0, depth - 1)
        i++
      }
    }
    return n
  }

  if (shell === 'bash') bash(0, '')
  else powershell(0, '')
  return { view: out.join(''), heredocs, comments }
}

/** Whether the text before the newline at `at`, past blank lines, ends with a single `|`, so that the pipeline goes on. */
const endsWithPipe = (view: string, at: number): boolean => {
  let k = at - 1
  while (k >= 0 && /[ \t\r\n]/.test(view.charAt(k))) k--
  return view.charAt(k) === '|' && view.charAt(k - 1) !== '|'
}

/**
 * Splits a masked command into statements, each a pipeline of stages holding words and redirects.
 * @param command - The command as the tool received it.
 * @param view - Its masked view.
 * @param shell - The shell that runs it.
 * @returns The statements that hold a word, each with whether its group's output is captured.
 */
const split = (command: string, view: string, shell: Shell): Statement[] => {
  const statements: Statement[] = []
  const frames: { statement: Statement; stage: Stage; opener: string }[] = []
  const blankStage = (start: number): Stage => ({ words: [], redirects: [], start, end: start, mergedPipe: false })
  let statement: Statement = { stages: [], captured: false }
  let stage = blankStage(0)
  let word: number | undefined
  let target: Redirect | undefined

  const endWord = (at: number) => {
    if (word === undefined) return
    const done = { start: word, end: at, text: command.slice(word, at) }
    word = undefined
    if (target) {
      target.target = done
      target.end = at
      target = undefined
    } else {
      stage.words.push(done)
    }
  }
  const endStage = (at: number, mergedPipe = false) => {
    endWord(at)
    target = undefined
    statement.stages.push({ ...stage, end: at, mergedPipe })
    stage = blankStage(at + 1)
  }
  const endStatement = (at: number) => {
    endStage(at)
    if (statement.stages.some(s => s.words.length > 0)) statements.push(statement)
    statement = { stages: [], captured: statement.captured }
  }
  const open = (opener: string, at: number) => {
    endWord(at)
    target = undefined
    frames.push({ statement, stage, opener })
    const captured = statement.captured || ['$(', '`', '<('].includes(opener) || (shell === 'powershell' && (opener === '(' || opener === '@('))
    statement = { stages: [], captured }
    stage = blankStage(at + opener.length)
  }
  const close = (at: number) => {
    endStatement(at)
    const frame = frames.pop()
    if (frame) {
      statement = frame.statement
      stage = frame.stage
    }
  }
  const redirect = (at: number) => {
    const prefix = word === undefined ? '' : command.slice(word, at)
    const fd = (shell === 'bash' ? /^(\d+|&)$/ : /^(\d+|\*)$/).test(prefix) ? prefix : ''
    if (fd) word = undefined
    else endWord(at)
    let k = at + 1
    if (view.startsWith('>>', at) || view.startsWith('>|', at)) k++
    else if (view.startsWith('<<', at)) k += view.charAt(at + 2) === '<' || view.charAt(at + 2) === '-' ? 2 : 1
    if (view.charAt(k) === '&') k++
    const found: Redirect = { start: at - fd.length, end: k, fd, op: command.slice(at, k) }
    stage.redirects.push(found)
    target = found
    return k
  }

  let i = 0
  while (i < view.length) {
    const c = view.charAt(i)
    const next = view.charAt(i + 1)
    if (c === ' ' || c === '\t' || c === '\r') {
      endWord(i)
      i++
    } else if (c === '\n' && endsWithPipe(view, i)) {
      endWord(i)
      i++
    } else if (c === '\n' || c === ';' || (c === '&' && next === '&') || (c === '|' && next === '|')) {
      endStatement(i)
      i += c === '\n' || c === ';' ? 1 : 2
    } else if (c === '|') {
      const merged = shell === 'bash' && next === '&'
      endStage(i, merged)
      i += merged ? 2 : 1
    } else if (c === '&' && shell === 'bash' && next !== '>') {
      endStatement(i)
      i++
    } else if ((c === '<' || c === '>') && shell === 'bash' && next === '(') {
      open(c + next, i)
      i += 2
    } else if (c === '<' || c === '>') {
      i = redirect(i)
    } else if ((c === '$' && next === '(') || (shell === 'powershell' && c === '@' && (next === '(' || next === '{'))) {
      open(c + next, i)
      i += 2
    } else if (c === '(' || c === '{' || (c === '`' && shell === 'bash' && frames.at(-1)?.opener !== '`')) {
      open(c, i)
      i++
    } else if (c === ')' || c === '}' || (c === '`' && shell === 'bash')) {
      close(i)
      i++
    } else {
      word ??= i
      i++
    }
  }
  while (frames.length > 0) close(view.length)
  endStatement(view.length)
  return statements
}

/** A word without one pair of surrounding quotes. */
const unquote = (text: string): string => text.replace(/^(['"])([\s\S]*)\1$/, '$2')

/** The lowercase file name a word names, without its folders. */
const basename = (text: string): string => unquote(text).split(/[\\/]/).pop()?.toLowerCase() ?? ''

/** Whether a PowerShell stage starts with a variable assignment such as `$x = `. */
const assigns = (words: Word[]): boolean => /^\$/.test(words[0]?.text ?? '') && /^[-+*/]?=$/.test(words[1]?.text ?? '')

/**
 * Finds the word a stage runs, past variable assignments, the PowerShell call operator, and Bash wrappers such as `env` or `xargs`.
 * @param words - The stage's words.
 * @param shell - The shell that runs it.
 * @returns The word's index, or -1 when the stage runs nothing.
 */
const commandIndex = (words: Word[], shell: Shell): number => {
  if (shell === 'powershell') {
    let i = assigns(words) ? 2 : 0
    if (words[i]?.text === '&' || words[i]?.text === '.') i++
    return i < words.length ? i : -1
  }
  let wrapped = false
  let duration = false
  for (let i = 0; i < words.length; i++) {
    const text = words[i]?.text ?? ''
    if (text === 'command' && /^-[vV]$/.test(words[i + 1]?.text ?? '')) return i
    if (BASH_KEYWORDS.has(text) && !wrapped) continue
    if (duration && TIMEOUT_VALUE_FLAG.test(text)) {
      i++
    } else if (duration && !text.startsWith('-')) {
      duration = false
    } else if (BASH_WRAPPERS.has(text)) {
      wrapped = true
      duration = text === 'timeout'
    } else if (!/^[A-Za-z_]\w*=/.test(text) && !(wrapped && text.startsWith('-'))) return i
  }
  return -1
}

/** The word a stage runs, if it runs one. */
const commandOf = (stage: Stage, shell: Shell): Word | undefined => stage.words[commandIndex(stage.words, shell)]

/** An edit that removes a span and the blanks before it. */
const cut = (command: string, start: number, end: number): Edit => {
  let from = start
  while (from > 0 && /[ \t]/.test(command.charAt(from - 1))) from--
  return { start: from, end, text: '' }
}

/** The descriptor prefix that redirects every stream: `&>` in Bash, `*>` in PowerShell. */
const ALL_STREAMS: Record<Shell, string> = { bash: '&', powershell: '*' }

/** Whether a redirect sends stderr into stdout (`2>&1`, and `*>&1` in PowerShell). */
const isMerge = (redirect: Redirect, shell: Shell): boolean =>
  (redirect.fd === '2' || (shell === 'powershell' && redirect.fd === '*')) && redirect.op === '>&' && redirect.target?.text === '1'

/** Whether a redirect writes to a `.json` or `.jsonl` file. */
const toJsonFile = (redirect: Redirect): boolean => (redirect.op === '>' || redirect.op === '>>') && /\.jsonl?$/i.test(unquote(redirect.target?.text ?? ''))

/** Whether a stage parses its input as JSON. */
const readsJson = (command: string, stage: Stage, shell: Shell): boolean => {
  const word = commandOf(stage, shell)
  if (!word) return false
  const name = basename(word.text).replace(/\.exe$/, '')
  const raw = command.slice(word.end, stage.end)
  const view = mask(raw, shell).view
  if (RAW_READERS.test(name) && RAW_INPUT.test(view)) return false
  const rest = raw.split('').map((char, k) => (view.charAt(k) === ' ' && !/\s/.test(char) ? ' ' : char)).join('')
  return JSON_READERS.has(name) || (PYTHON.test(name) && /-m\s*json\.tool|json\.loads?\(/.test(rest)) || (name === 'node' && rest.includes('JSON.parse('))
}

/** `python3` run on Windows, where no real `python3` is installed. */
const python3 = ({ shell, facts, statements }: Parsed): Hit | undefined => {
  if (!facts.windows || facts.realPython3) return undefined
  const edits = statements.flatMap(({ stages }) =>
    stages.flatMap(stage => {
      const word = commandOf(stage, shell)
      return word && /^python3(\.exe)?$/i.test(unquote(word.text)) ? [{ start: word.start, end: word.end, text: word.text.replace(/python3/i, 'python') }] : []
    }),
  )
  return edits.length > 0 ? { ...FINDINGS.python3, edits } : undefined
}

/** Stderr merged into a stream that a JSON reader parses or that lands in a JSON file. */
const stderr = ({ command, shell, statements }: Parsed): Hit | undefined => {
  const edits = new Map<number, Edit>()
  for (const { stages } of statements) {
    stages.forEach((stage, index) => {
      if (stages.slice(index + 1).some(later => readsJson(command, later, shell))) {
        for (const redirect of stage.redirects) if (isMerge(redirect, shell)) edits.set(redirect.start, cut(command, redirect.start, redirect.end))
        if (stage.mergedPipe) edits.set(stage.end, { start: stage.end + 1, end: stage.end + 2, text: '' })
      }
      stage.redirects.forEach((redirect, k) => {
        if (!toJsonFile(redirect)) return
        if (redirect.fd === ALL_STREAMS[shell]) edits.set(redirect.start, { start: redirect.start, end: redirect.start + 1, text: '' })
        else if (redirect.fd === '' || redirect.fd === '1')
          for (const merge of stage.redirects.slice(k + 1)) if (isMerge(merge, shell)) edits.set(merge.start, cut(command, merge.start, merge.end))
      })
    })
  }
  return edits.size > 0 ? { ...FINDINGS.stderr, edits: [...edits.values()] } : undefined
}

/** A Bash heredoc whose body is too long for the agent Bash tool on Windows. */
/** Gives an exact recipe only for a single, simple literal heredoc with no other shell operations. */
const literalHeredocAdvice = (command: string, doc: Heredoc): string | undefined => {
  if (command.includes('\r')) return undefined
  const header = command.slice(0, doc.start).replace(/\n$/, '')
  const match = /^([^\n]+?)\s*<<\s*(['"])([A-Za-z_][A-Za-z0-9_]*)\2[ \t]*$/.exec(header)
  if (!match) return undefined
  const [ , invocation, , delimiter ] = match
  const bodyLines = command.slice(doc.start).split('\n')
  if (bodyLines[doc.lines] !== delimiter || bodyLines.slice(doc.lines + 1).some(line => line !== '')) return undefined
  const body = 'Copy exactly lines 2 through ' + (doc.lines + 1) + ' of the original command, including the final newline but excluding the delimiter.'
  const destination = /^cat[ \t]+>[ \t]*([A-Za-z0-9_./-]+)$/.exec(invocation ?? '')
  if (destination && destination[1] && !destination[1].startsWith('-')) {
    return 'Use the Write tool with \x60file_path\x60 and \x60content\x60. Read an existing file first. Resolve ' + JSON.stringify(destination[1]) + ' against the shell working directory. ' + body + ' Confirm that replacing the destination is intended.'
  }
  if (/^(?:python(?:3(?:\.\d+)?)?|py|bash)(?:[ \t]+[A-Za-z0-9_./-]+)*$/.test(invocation ?? '')) {
    return 'Use the Write tool with \x60file_path\x60 and \x60content\x60. Choose a new scratch file and ' + body + ' Run the original invocation with stdin redirected from that scratch file: ' + invocation + ' < "ABSOLUTE_SCRATCH_PATH". Keep the original arguments; do not execute the scratch file as a script instead.'
  }
  return undefined
}

const heredoc = ({ command, shell, facts, heredocs }: Parsed): Hit | undefined => {
  if (shell !== 'bash' || !facts.windows || !heredocs.some(doc => doc.lines > HEREDOC_LINES)) return undefined
  const advice = heredocs.length === 1 && heredocs[0] ? literalHeredocAdvice(command, heredocs[0]) : undefined
  return advice ? { ...FINDINGS.heredoc, advice } : FINDINGS.heredoc
}

/** A redirect that takes stdout out of the context: `> f`, `1> f`, `&> f`, `*> f`; not `2> f`, nor a copy to a descriptor such as `>&2`. */
const takesStdout = ({ fd, op, target }: Redirect): boolean =>
  op.startsWith('>') && ['', '1', '&', '*'].includes(fd) && !(op.endsWith('&') && /^\d+$/.test(target?.text ?? ''))

/** The stage of a statement that prints straight into the context: alone in its pipeline, not captured, stdout not redirected. */
const printingStage = ({ stages, captured }: Statement): Stage | undefined => {
  const [stage] = stages
  return stage && stages.length === 1 && !captured && !stage.redirects.some(takesStdout) ? stage : undefined
}

/** The files a stage prints whole, as the shell words name them; none when a flag may bound the print. */
const wholePrints = (stage: Stage, shell: Shell): string[] => {
  const at = commandIndex(stage.words, shell)
  const name = basename(stage.words[at]?.text ?? '')
  if (at < 0 || !PRINTERS.has(name) || stage.redirects.some(r => r.op.startsWith('<'))) return []
  const args = stage.words.slice(at + 1).map(w => w.text)
  const files: string[] = []
  for (let k = 0; k < args.length; k++) {
    const arg = args[k] ?? ''
    if (!arg.startsWith('-')) files.push(unquote(arg))
    else if (name === 'get-content' || name === 'gc') {
      if (!WHOLE_PRINT_FLAG.test(arg)) return []
      if (VALUE_FLAG.test(arg)) {
        k++
        if (/^-(path|literalpath)$/i.test(arg)) files.push(unquote(args[k] ?? ''))
      }
    }
  }
  return files.filter(file => file !== '' && file !== '-' && !COMPUTED_WORD.test(file))
}

/** The total lines of the `sed -n` ranges a stage prints from a file, or 0 when it is not such a print. */
const sedLines = (stage: Stage, shell: Shell): number => {
  const at = commandIndex(stage.words, shell)
  if (at < 0 || basename(stage.words[at]?.text ?? '') !== 'sed') return 0
  const args = stage.words.slice(at + 1).map(w => unquote(w.text))
  const flag = args.findIndex(arg => arg === '-n')
  const script = args[flag + 1] ?? ''
  if (flag < 0 || !SED_RANGES.test(script) || args.length <= flag + 2) return 0
  return script
    .split(';')
    .filter(Boolean)
    .map(range => range.replace('p', '').split(',').map(Number))
    .reduce((total, [from = 0, to = 0]) => total + Math.max(0, to - from + 1), 0)
}

/** A path that names its folder from a root or a drive, so the current folder does not change it. */
const ABSOLUTE_PATH = /^([\\/]|[A-Za-z]:)/

/** The path of a printed file, joined to the directory that a `cd` earlier in the command moved to. */
const located = (file: string, directory: string | undefined): string =>
  !directory || ABSOLUTE_PATH.test(file) ? file : `${directory}/${file}`

/**
 * Names the files a command prints whole, so that the caller can read their sizes for the guard.
 * @param command - The command as the tool received it.
 * @param shell - The shell that runs it.
 * @returns The paths as the rules look them up in `Facts.fileBytes`, joined to an earlier `cd`.
 */
export const printedFiles = (command: string, shell: Shell): string[] => {
  const statements = split(command, mask(command, shell).view, shell)
  const files: string[] = []
  let directory: string | undefined
  for (const statement of statements) {
    const stage = printingStage(statement)
    if (!stage) continue
    const at = commandIndex(stage.words, shell)
    if (basename(stage.words[at]?.text ?? '') === 'cd') {
      const target = unquote(stage.words[at + 1]?.text ?? '')
      directory = target && !COMPUTED_WORD.test(target) ? located(target, directory) : undefined
    } else {
      files.push(...wholePrints(stage, shell).map(file => located(file, directory)))
    }
  }
  return [...new Set(files)]
}

/** The commands that change the shell's folder, by their lowercased name: set it, push the current one, or pop back. */
const LOCATION_COMMANDS: Record<Shell, Map<string, 'set' | 'push' | 'pop'>> = {
  bash: new Map([['cd', 'set'], ['pushd', 'push'], ['popd', 'pop']]),
  powershell: new Map([
    ['cd', 'set'], ['chdir', 'set'], ['sl', 'set'], ['set-location', 'set'],
    ['pushd', 'push'], ['push-location', 'push'], ['popd', 'pop'], ['pop-location', 'pop'],
  ]),
}

/**
 * PowerShell common parameters that leave a location command's folder unchanged: switches, then those taking a value.
 * Either may carry its value after a colon (`-Verbose:$false`, `-ErrorAction:Stop`).
 */
const LOCATION_SWITCH = /^-(passthru|verbose|vb|debug|db)(:.*)?$/i
const LOCATION_VALUED = /^-(erroraction|ea|warningaction|wa|informationaction|infa|errorvariable|ev|warningvariable|wv|informationvariable|iv|outvariable|ov|outbuffer|ob|pipelinevariable|pv)(:.*)?$/i
/** The Bash `cd` options that keep the folder it names: `-L`, `-P`, `-e` and `-@`, alone or grouped. */
const BASH_CD_OPTION = /^-[LPe@]+$/

/** The arguments of a location command without the options and PowerShell common parameters that do not choose its folder. */
const locationArgs = (args: string[], shell: Shell, name: string): string[] => {
  if (shell !== 'powershell') {
    if (name !== 'cd') return args
    let k = 0
    while (k < args.length && BASH_CD_OPTION.test(args[k] ?? '')) k++
    return args.slice(k)
  }
  const kept: string[] = []
  for (let k = 0; k < args.length; k++) {
    const arg = args[k] ?? ''
    const valued = LOCATION_VALUED.exec(arg)
    if (valued) {
      if (valued[2] === undefined) k++
    } else if (!LOCATION_SWITCH.test(arg)) kept.push(arg)
  }
  return kept
}

/** The folder a `set` or `push` location command names, or undefined for any form these rules do not parse (no folder, `-`, another parameter). */
const locationTarget = (args: string[]): string | undefined => {
  const [first = '', second = ''] = args
  if (args.length === 1 && !first.startsWith('-')) return first
  if (args.length === 2 && (first === '--' || /^-(literal)?path$/i.test(first))) return second
  return undefined
}

/**
 * The worktrees that a `git worktree remove` of the command names, as the shell words give them, so the caller can
 * look for the links inside. A path is joined to the `-C` folder or to the folder that an earlier `cd`, `Set-Location`,
 * `pushd` or `popd` (or one of their aliases, in any case) moved to. After a move these rules cannot follow, the folder
 * is unknown: an absolute path is still named, a relative one is not. A path the shell computes is never named.
 * @param command - The command as the tool received it.
 * @param shell - The shell that runs it.
 * @returns The paths as the rules look them up in `Facts.worktreeLinks`.
 */
export const removedWorktrees = (command: string, shell: Shell): string[] => {
  const statements = split(command, mask(command, shell).view, shell)
  const worktrees: string[] = []
  // The folder each relative path is joined to; `unknown` once a move these rules cannot follow leaves it unnamed.
  // An absolute path never depends on it, so it is still named, and an absolute move makes the folder known again.
  let directory: string | undefined
  let unknown = false
  const pushed: { directory: string | undefined; unknown: boolean }[] = []
  const moveTo = (target: string | undefined): void => {
    if (!target || COMPUTED_WORD.test(target)) unknown = true
    else if (ABSOLUTE_PATH.test(target)) ({ directory, unknown } = { directory: target, unknown: false })
    else directory = located(target, directory)
  }
  for (const { stages } of statements) {
    for (const stage of stages) {
      const at = commandIndex(stage.words, shell)
      const name = basename(stage.words[at]?.text ?? '')
      if (at < 0) continue
      const location = LOCATION_COMMANDS[shell].get(name)
      if (location) {
        const args = locationArgs(stage.words.slice(at + 1).map(w => unquote(w.text)), shell, name)
        if (location === 'pop') {
          const previous = args.length === 0 ? pushed.pop() : undefined
          if (previous) ({ directory, unknown } = previous)
          else unknown = true
          continue
        }
        if (location === 'push') pushed.push({ directory, unknown })
        // A bare PowerShell `Push-Location` only saves the folder; a bare Bash `pushd` swaps the top two, which stays unknown.
        if (location === 'push' && shell === 'powershell' && args.length === 0) continue
        moveTo(locationTarget(args))
        continue
      }
      if (name !== 'git' && name !== 'git.exe') continue
      const args = stage.words.slice(at + 1).map(w => unquote(w.text))
      let folder = directory
      let folderUnknown = unknown
      let k = 0
      for (; k < args.length && (args[k] ?? '').startsWith('-'); k++) {
        const flag = args[k] ?? ''
        if (flag === '-C' || flag === '-c') {
          const value = args[++k] ?? ''
          if (flag !== '-C') continue
          if (!value || COMPUTED_WORD.test(value)) folderUnknown = true
          else if (ABSOLUTE_PATH.test(value)) ({ folder, folderUnknown } = { folder: value, folderUnknown: false })
          else folder = located(value, folder)
        }
      }
      if (args[k] !== 'worktree' || args[k + 1] !== 'remove') continue
      for (const arg of args.slice(k + 2)) {
        if (arg.startsWith('-') || arg === '' || COMPUTED_WORD.test(arg)) continue
        if (ABSOLUTE_PATH.test(arg) || !folderUnknown) worktrees.push(located(arg, folder))
      }
    }
  }
  return [...new Set(worktrees)]
}

/** A raw `git worktree remove` of a worktree that holds a link to a folder outside it, which Git for Windows empties. */
const worktreeRemove = ({ command, shell, facts }: Parsed): Hit | undefined => {
  if (!facts.windows) return undefined
  const removed = removedWorktrees(command, shell)
  const links = removed.flatMap(worktree => facts.worktreeLinks?.[worktree] ?? [])
  if (links.length === 0) return undefined
  const cut = removed.some(worktree => facts.worktreeCut?.includes(worktree))
  const shown = links.slice(0, WORKTREE_LINKS_SHOWN)
  const rmdir = shell === 'bash' ? 'cmd //c rmdir' : 'cmd /c rmdir'
  const lines = shown.map(link => `${rmdir} "${link.replace(/\//g, '\\')}"`)
  const listing = shell === 'bash'
    ? '`powershell -NoProfile -Command "Get-ChildItem -LiteralPath <worktree> -Recurse -Force -Attributes ReparsePoint"`'
    : '`Get-ChildItem -LiteralPath <worktree> -Recurse -Force -Attributes ReparsePoint`'
  const more = links.length > shown.length ? [`...and ${links.length - shown.length} more link(s): list them with ${listing}.`] : []
  const advice = [
    `This worktree holds ${links.length} link(s) to a folder outside it. Delete each by itself, never recursively:`,
    ...lines,
    ...more,
    ...(cut ? [`The search stopped at its time limit, so there may be more: list them with ${listing} and delete those too before the removal.`] : []),
    'Symbolic links the repository tracks (`git ls-files -s` mode 120000, not junctions) are left out of this list. If Git could not answer in time, one may still be listed: leave it, and once only such tracked links remain listed, rerun the removal with the line comment `# shell-guard: allow`.',
    'Confirm each is gone, then run the same `git worktree remove` again (the cleanup skill\'s `worktree_cleanup.py finish` does both).',
  ].join('\n')
  return { ...FINDINGS.worktreeLinks, advice }
}

/** A large file printed whole, or `sed -n` ranges that print too many lines, straight into the context. */
const filePrint = ({ command, shell, facts, statements }: Parsed): Hit | undefined => {
  const wide = statements.some(statement => {
    const stage = printingStage(statement)
    return stage !== undefined && sedLines(stage, shell) > WIDE_PRINT_LINES
  })
  const large = printedFiles(command, shell).some(file => (facts.fileBytes?.[file] ?? 0) >= LARGE_FILE_BYTES)
  return wide || large ? FINDINGS.filePrint : undefined
}

/** Python output piped, redirected or captured on Windows without UTF-8. */
const encoding = ({ command, shell, facts, statements }: Parsed): Hit | undefined => {
  if (!facts.windows || facts.utf8 || UTF8_SET.test(command)) return undefined
  const exposed = statements.some(({ stages, captured }) =>
    stages.some((stage, index) => {
      const word = commandOf(stage, shell)
      if (!word || !PYTHON.test(basename(word.text))) return false
      const args = stage.words.slice(stage.words.indexOf(word) + 1).map(w => w.text)
      if (args.some(a => VERSION_FLAG.test(a)) && args.every(a => VERSION_FLAG.test(a) || LAUNCHER_FLAG.test(a))) return false
      const redirected = stage.redirects.some(r => (r.fd === '' || r.fd === '1' || r.fd === ALL_STREAMS[shell]) && /^>[>|]?$/.test(r.op))
      return captured || redirected || index < stages.length - 1 || (shell === 'powershell' && assigns(stage.words))
    }),
  )
  const prefix = shell === 'bash' ? 'export PYTHONIOENCODING=utf-8; ' : "$env:PYTHONIOENCODING = 'utf-8'; "
  return exposed ? { ...FINDINGS.encoding, edits: [{ start: 0, end: 0, text: prefix }] } : undefined
}

/** A `.env` file name, with an optional environment suffix, but not a template such as `.env.example`. */
const ENV_FILE = /^\.env(\.(?!(example|sample|template|dist|defaults|d\.ts)$)[\w-]+)*$/i

/** The commands that print their input or pass it on unchanged, so a dump piped into them still reaches the context. */
const PASS_THROUGH = new Set(['sort', 'head', 'tail', 'cat', 'less', 'more', 'uniq', 'column', 'tee', 'sort-object', 'format-table', 'format-list', 'ft', 'fl', 'out-string', 'out-host'])

/** Whether a Format-Table or Format-List stage names properties and none of them is a wildcard, `Value` or a computed one, so the values may be left out. */
const selectsProperties = (command: string, stage: Stage, shell: Shell): boolean => {
  const at = commandIndex(stage.words, shell)
  if (!/^(format-table|format-list|ft|fl)$/.test(basename(stage.words[at]?.text ?? ''))) return false
  // A computed property, a subexpression or an escaped name is an argument that the word list does not hold.
  if (/@\{|\{|\(/.test(mask(command, shell).view.slice(stage.words[at]!.end, stage.end)) || command.slice(stage.words[at]!.end, stage.end).includes('`')) return false
  const args = stage.words.slice(at + 1).map(w => unquote(w.text))
  const properties: string[] = []
  for (let k = 0; k < args.length; k++) {
    const arg = args[k] ?? ''
    if (/^-property$/i.test(arg)) properties.push(...(args[++k] ?? '').split(','))
    // A colon-bound value, such as `-GroupBy:Value`, can show values too, so it is checked like a property.
    else if (/^-[\w-]+:/.test(arg)) properties.push(...arg.slice(arg.indexOf(':') + 1).split(','))
    else if (!arg.startsWith('-')) properties.push(...arg.split(','))
  }
  const names = properties.map(name => unquote(name.trim()).toLowerCase()).filter(name => name !== '')
  return names.length > 0 && names.every(name => !/^(value|.*[*?\[@{}$].*)$/.test(name))
}

/** Whether a stage is a bare dump of the whole environment (`env`, `printenv`, `set`, `export -p`, `declare -x`) or of a PowerShell `Env:` drive. */
const dumpsEnvironment = (command: string, stage: Stage, shell: Shell): boolean => {
  const words = stage.words.map(w => unquote(w.text))
  if (shell === 'powershell') {
    const at = commandIndex(stage.words, shell)
    const name = basename(words[at] ?? '')
    const args = words.slice(at + 1).filter(arg => !/^-(path|literalpath)$/i.test(arg))
    return ['get-childitem', 'gci', 'ls', 'dir'].includes(name) && args.some(arg => /^env:[\\/]?\*?$/i.test(arg)) && !args.some(arg => /^-/.test(arg) && !/^-(force|recurse)$/i.test(arg))
  }
  // A command substitution or process substitution is an argument that the word list does not hold.
  const first = words.findIndex(word => !/^[A-Za-z_]\w*=/.test(word))
  const word = stage.words[first]
  if (word && /\$\(|`|<\(|>\(/.test(mask(command, shell).view.slice(word.end, stage.end))) return false
  const name = basename(words[first] ?? '')
  const args = words.slice(first + 1)
  if (name === 'env' || name === 'printenv') return args.every(arg => arg === '-0' || arg === '--null')
  if (name === 'set') return args.length === 0
  if (name === 'export') return args.length === 0 || args.every(arg => arg === '-p')
  if (name === 'declare' || name === 'typeset') return args.length > 0 && args.every(arg => /^-[xp]+$/.test(arg))
  return false
}

/** Whether a stage prints a `.env` file whole. */
const printsEnvFile = (stage: Stage, shell: Shell): boolean => {
  const at = commandIndex(stage.words, shell)
  if (at < 0 || !PRINTERS.has(basename(stage.words[at]?.text ?? ''))) return false
  return stage.words.slice(at + 1).some(word => ENV_FILE.test(basename(word.text)))
}

/** The whole environment or a `.env` file printed straight into the context, alone or through a pass-through filter. */
const envDump = ({ command, shell, statements }: Parsed): Hit | undefined => {
  const hit = statements.some(({ stages, captured }) => {
    const [first, ...rest] = stages
    if (!first || captured || (shell === 'powershell' && assigns(first.words)) || stages.some(stage => stage.redirects.some(takesStdout))) return false
    const passes = rest.every(stage => PASS_THROUGH.has(basename(stage.words[commandIndex(stage.words, shell)]?.text ?? '')) && !selectsProperties(command, stage, shell))
    return (dumpsEnvironment(command, first, shell) || printsEnvFile(first, shell)) && passes
  })
  return hit ? FINDINGS.envDump : undefined
}

const RULES = [python3, stderr, heredoc, encoding, filePrint, envDump, worktreeRemove]

/** Every rule's hit on one version of the command. */
const inspect = (command: string, shell: Shell, facts: Facts): Hit[] => {
  const { view, heredocs } = mask(command, shell)
  const parsed: Parsed = { command, shell, facts, heredocs, statements: split(command, view, shell) }
  return RULES.flatMap(rule => rule(parsed) ?? [])
}

/** The command with edits that do not overlap applied. */
const apply = (command: string, edits: Edit[]): string =>
  [...edits].sort((a, b) => b.start - a.start).reduce((text, edit) => text.slice(0, edit.start) + edit.text + text.slice(edit.end), command)

/** A finding without its edits. */
const toFinding = ({ entry, why, advice }: Hit): Finding => (advice === undefined ? { entry, why } : { entry, why, advice })

/**
 * Finds the documented pitfalls of a command and, when each has a fix, the corrected command.
 * @param command - The command as the tool received it.
 * @param shell - The shell that runs it.
 * @param facts - What is known about the machine.
 * @returns The findings in rule order, with `fixed` when every finding could be corrected; none when a comment of the command holds the marker.
 */
export const analyze = (command: string, shell: Shell, facts: Facts): Report => {
  if (mask(command, shell).comments.some(text => text.toLowerCase().includes(MARKER))) return { findings: [] }
  const findings: Finding[] = []
  let current = command
  for (let round = 0; round < ROUNDS; round++) {
    const hits = inspect(current, shell, facts)
    for (const hit of hits) if (!findings.some(f => f.entry === hit.entry)) findings.push(toFinding(hit))
    const [first] = hits
    if (!first) return findings.length > 0 ? { findings, fixed: current } : { findings }
    if (!first.edits || hits.some(hit => !hit.edits)) return { findings }
    const corrected = apply(current, first.edits)
    if (corrected === current) return { findings }
    current = corrected
  }
  return { findings }
}

/**
 * Writes the text the model reads when the guard refuses a command.
 * @param report - A report with at least one finding.
 * @returns Each pitfall with its entry, then the corrected command or the advice, then how to run the command unchanged.
 */
export const refusal = (report: Report): string =>
  [
    'shell-guard refused this command:',
    ...report.findings.map(f => `- ${f.why} (Agent Context common-problems/${f.entry})`),
    ...(report.fixed === undefined ? report.findings.flatMap(f => (f.advice ? [f.advice] : [])) : ['Corrected command:', report.fixed]),
    `To run it unchanged, add the line comment \`${MARKER}\`.`,
  ].join('\n')
