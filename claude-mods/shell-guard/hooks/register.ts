import type { EngineInterface, Register } from 'claude-code'

import { BACKGROUND_REFUSAL, backgroundLimit, capped, uncapped } from './background'
import { analyze, LARGE_FILE_BYTES, printedFiles, refusal, removedWorktrees, WIDE_PRINT_LINES, type Facts, type Report, type Shell } from './rules'
import { bump, lesson, rewritable } from './teach'

/** The `$.store` key of the per-entry counts. */
const COUNTS = 'counts'

/** How long the `python3` or `timeout` lookup may take. */
const LOOKUP_MS = 5000

/** Prints one line per path: its size in bytes, or -1 when it is not a readable file. */
const SIZES = 'import os,sys;[print(os.path.getsize(p) if os.path.isfile(p) else -1) for p in sys.argv[1:]]'

/** Measures a bounded page without sending any file content back to the model. */
const PAGE = [
  'import json, os, stat, sys',
  'path, offset, budget, cap = sys.argv[1:]',
  'offset, budget, cap = int(offset), int(budget), int(cap)',
  'if not stat.S_ISREG(os.stat(path).st_mode): sys.exit(1)',
  'with open(path, "rb") as f:',
  '    skip = offset - 1',
  '    scan_left = 8 * 1024 * 1024',
  '    while skip:',
  '        if not scan_left:',
  '            print(json.dumps({"limit": 0, "more": True, "scanLimited": True}))',
  '            sys.exit(0)',
  '        block = f.read(min(65536, scan_left))',
  '        scan_left -= len(block)',
  '        if not block: break',
  '        lines = block.count(b"\\n")',
  '        if lines < skip:',
  '            skip -= lines',
  '        else:',
  '            tail = block.split(b"\\n", skip)[-1]',
  '            f.seek(-len(tail), os.SEEK_CUR)',
  '            break',
  '    count, used, more = 0, 0, False',
  '    while count < cap:',
  '        remaining = budget - used - 16',
  '        if remaining <= 0:',
  '            more = bool(f.read(1))',
  '            break',
  '        line = f.readline(remaining + 1)',
  '        if not line: break',
  '        if len(line) > remaining:',
  '            more = True',
  '            break',
  '        used += len(line) + 16',
  '        count += 1',
  '    else: more = bool(f.read(1))',
  '    print(json.dumps({"limit": count, "more": more}))',
].join('\n')

/** How long the walk of the worktrees of a `git worktree remove` may take: the probe stops itself 1 s sooner and answers what it found. */
const WALK_MS = 8000

/**
 * Prints a JSON object: for each argument folder, the folder links (junctions or symbolic links) inside it whose target
 * lies outside it, and whether the deadline cut the walk short. A symbolic link that Git tracks there (mode 120000) is
 * left out: Git wrote it from the repository, and deleting it would only dirty the worktree. A junction always counts,
 * even at a tracked path, and every link counts when Git cannot answer in time.
 */
const LINKS = [
  'import json, os, stat, subprocess, sys, time',
  'def is_link(path):',
  '    try: status = os.lstat(path)',
  '    except OSError: return False',
  '    return stat.S_ISLNK(status.st_mode) or getattr(status, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)',
  'def outside(target, root):',
  '    try: return os.path.commonpath([os.path.normcase(target), root]) != root',
  '    except ValueError: return True',
  'def links_of(folder, deadline):',
  '    root = os.path.normcase(os.path.realpath(folder))',
  '    found, pending = [], [folder]',
  '    while pending and time.monotonic() < deadline:',
  '        try: entries = list(os.scandir(pending.pop()))',
  '        except OSError: continue',
  '        for entry in entries:',
  '            if entry.name == ".git": continue',
  '            if is_link(entry.path):',
  '                if os.path.isdir(entry.path) and outside(os.path.normcase(os.path.realpath(entry.path)), root): found.append(entry.path.replace(os.sep, "/"))',
  '            elif entry.is_dir(follow_symlinks=False): pending.append(entry.path)',
  '    return {"links": untracked(folder, found, deadline), "cut": bool(pending)}',
  'def untracked(folder, found, deadline):',
  '    symbolic = [p for p in found if os.path.islink(p)]',
  '    if not symbolic: return found',
  '    names = [os.path.relpath(p, folder).replace(os.sep, "/") for p in symbolic]',
  '    left = deadline - time.monotonic()',
  '    if left <= 0: return found',
  '    try: listed = subprocess.run(["git", "--literal-pathspecs", "-C", folder, "ls-files", "-s", "-z", "--", *names], capture_output=True, timeout=left)',
  '    except (OSError, subprocess.SubprocessError): return found',
  '    if listed.returncode != 0: return found',
  '    tracked = {os.fsdecode(r.split(b"\\t", 1)[1]) for r in listed.stdout.split(b"\\0") if r.startswith(b"120000 ") and b"\\t" in r}',
  '    return [p for p in found if not (p in symbolic and os.path.relpath(p, folder).replace(os.sep, "/") in tracked)]',
  'deadline = time.monotonic() + float(sys.argv[1])',
  'print(json.dumps({p: links_of(p, deadline) for p in sys.argv[2:] if os.path.isdir(p) and not is_link(p)}))',
].join('\n')

/** A page includes a conservative allowance for line numbering in the Read result. */
type ReadPage = { limit: number; more: boolean; scanLimited?: boolean }

/** Uses cheap engine metadata for small files, and a bounded probe only for large regular files. */
const pageFor = async ($: EngineInterface, path: string, offset: number): Promise<ReadPage | undefined> => {
  const stat = await $.fs.stat(path)
  if (stat.kind !== 'file' || stat.size < LARGE_FILE_BYTES) return undefined
  const { exitCode, stdout } = await $.process.run(
    ['python', '-c', PAGE, path, String(offset), String(LARGE_FILE_BYTES), String(WIDE_PRINT_LINES)],
    { timeoutMs: LOOKUP_MS },
  )
  if (exitCode !== 0) return undefined
  const page = JSON.parse(stdout) as ReadPage
  return Number.isInteger(page.limit) && page.limit >= 0 && page.limit <= WIDE_PRINT_LINES && typeof page.more === 'boolean' &&
    (page.scanLimited === undefined || (page.scanLimited === true && page.limit === 0 && page.more))
    ? page
    : undefined
}

/** Read handles these non-text formats itself; a line limit does not apply to them. */
const NON_TEXT_READ = /\.(?:pdf|ipynb|png|jpe?g|gif|webp|bmp|tiff?|ico|avif)$/i

/** What a session keeps between calls: whether a real `python3` is installed, and whether GNU `timeout` is. */
type Memo = { realPython3?: Promise<boolean>; gnuTimeout?: Promise<boolean> }

/**
 * Reads the sizes of the files a command prints whole. Git Bash paths such as `/c/repo` are looked up as Windows paths.
 * @param $ - The engine interface.
 * @param files - The paths to look up.
 * @param windows - Whether the session runs on Windows.
 * @returns The size of each file it could read; none when the lookup fails, so that the command runs.
 */
const sizesOf = async ($: EngineInterface, files: string[], windows: boolean): Promise<Record<string, number>> => {
  if (files.length === 0) return {}
  const paths = files.map(file => (windows ? file.replace(/^\/([A-Za-z])\//, '$1:/') : file))
  const cwd = await Promise.resolve()
    .then(() => $.session.cwd())
    .catch(() => undefined)
  const { exitCode, stdout } = await $.process
    .run(['python', '-c', SIZES, ...paths], { timeoutMs: LOOKUP_MS, ...(cwd ? { cwd } : {}) })
    .catch(() => ({ exitCode: 1, stdout: '' }))
  if (exitCode !== 0) return {}
  const sizes = stdout.trim().split(/\s+/).map(Number)
  return Object.fromEntries(files.flatMap((file, k) => ((sizes[k] ?? -1) >= 0 ? [[file, sizes[k] as number]] : [])))
}

/**
 * Looks for the links that point outside each worktree a `git worktree remove` names. Only the worktrees the walk
 * could read are answered, so a lookup that fails lets the removal run.
 * @param $ - The engine interface.
 * @param worktrees - The paths as the command names them, relative ones to the session's folder.
 * @returns The outside links of each worktree and the worktrees whose walk the deadline cut short, empty when the lookup fails.
 */
const linksOf = async ($: EngineInterface, worktrees: string[]): Promise<{ links: Record<string, string[]>; cut: string[] }> => {
  const paths = worktrees.map(worktree => worktree.replace(/^\/([A-Za-z])\//, '$1:/'))
  const cwd = await Promise.resolve()
    .then(() => $.session.cwd())
    .catch(() => undefined)
  const { exitCode, stdout } = await $.process
    .run(['python', '-c', LINKS, String((WALK_MS - 1000) / 1000), ...paths], { timeoutMs: WALK_MS, ...(cwd ? { cwd } : {}) })
    .catch(() => ({ exitCode: 1, stdout: '' }))
  const none = { links: {}, cut: [] }
  if (exitCode !== 0) return none
  try {
    const found = JSON.parse(stdout) as Record<string, { links?: unknown; cut?: unknown } | null>
    const walks = worktrees.flatMap((worktree, k) => {
      const walk = found[paths[k] ?? '']
      const links = walk?.links
      return Array.isArray(links) && links.every(link => typeof link === 'string') && typeof walk?.cut === 'boolean'
        ? [{ worktree, links: links as string[], cut: walk.cut }]
        : []
    })
    return {
      links: Object.fromEntries(walks.map(walk => [walk.worktree, walk.links])),
      cut: walks.filter(walk => walk.cut).map(walk => walk.worktree),
    }
  } catch {
    return none
  }
}

/**
 * Reads what the rules need to know about the machine.
 * @param $ - The engine interface.
 * @param command - The command to judge.
 * @param shell - The shell that runs it.
 * @param memo - The session's memo, which keeps the `python3` lookup once made.
 * @returns The facts for this command.
 */
const factsFor = async ($: EngineInterface, command: string, shell: Shell, memo: Memo): Promise<Facts> => {
  const [os, encoding, utf8, systemRoot] = await Promise.all([
    $.env.get('OS'),
    $.env.get('PYTHONIOENCODING'),
    $.env.get('PYTHONUTF8'),
    $.env.get('SystemRoot'),
  ])
  const windows = os === 'Windows_NT'
  const where = `${systemRoot ?? 'C:\\Windows'}\\System32\\where.exe`
  const asksPython3 = windows && /\bpython3\b/i.test(command)
  if (asksPython3) {
    memo.realPython3 ??= $.process.run([where, 'python3'], { timeoutMs: LOOKUP_MS }).then(
      ({ exitCode, stdout }) => exitCode === 0 && stdout.split(/\r?\n/).some(line => line.trim() !== '' && !/\\WindowsApps\\/i.test(line)),
      () => false,
    )
  }
  const removed = windows ? removedWorktrees(command, shell) : []
  const walked = removed.length > 0 ? await linksOf($, removed) : undefined
  return {
    windows,
    realPython3: asksPython3 && ((await memo.realPython3) ?? false),
    utf8: /^utf-?8/i.test(encoding ?? '') || utf8 === '1',
    fileBytes: await sizesOf($, printedFiles(command, shell), windows),
    ...(walked ? { worktreeLinks: walked.links, worktreeCut: walked.cut } : {}),
  }
}

/** Where the lesson is written, under the user's home, for the Agent Context SessionStart settings hook to print. */
export const LESSON_FILE = '.agents/shell-guard.lesson.txt'

/** Where the stored counts are mirrored, under the user's home, for `scripts/agent_context_health.py` and the `ac-health` mod: `$.store` is private to this mod. */
export const COUNTS_FILE = '.agents/shell-guard.counts.json'

/**
 * Writes the session-start lesson for the next session and mirrors the stored counts, without the seeds, for the
 * health report. A mod's own `classic.SessionStart` hook is skipped where a managed plugin continues past the user
 * tier, so the core-tier settings hook prints the lesson file instead. A write that fails costs only that file.
 * @param $ - The engine interface.
 * @param counts - The stored counts, or anything unreadable.
 */
const writeFiles = async ($: EngineInterface, counts: unknown): Promise<void> => {
  let home: string | undefined
  try {
    home = (await $.env.get('USERPROFILE')) || (await $.env.get('HOME'))
  } catch {
    return
  }
  if (!home) return
  const root = home.replace(/\\/g, '/')
  try {
    await $.fs.write(`${root}/${LESSON_FILE}`, lesson(counts) ?? '')
  } catch {
    // The lesson is advice; the guard works without it.
  }
  try {
    await $.fs.write(`${root}/${COUNTS_FILE}`, `${JSON.stringify({ schemaVersion: 1, counts: bump(counts, { findings: [] }) }, null, 2)}\n`)
  } catch {
    // The mirror only reports the counts; the guard works without it.
  }
}

/**
 * Adds the report's findings to the stored counts and rewrites the lesson and the mirror. A store that fails costs only the count.
 * @param $ - The engine interface.
 * @param report - The findings of one command.
 */
const count = async ($: EngineInterface, report: Report): Promise<void> => {
  try {
    const counts = bump(await $.store.get(COUNTS), report)
    await $.store.set(COUNTS, counts)
    await writeFiles($, counts)
  } catch {
    // The counts only order the lesson; the verdict stands without them.
  }
}

/**
 * Reads the stored counts.
 * @param $ - The engine interface.
 * @returns The counts, or undefined when the store fails, so the lesson uses the seeds alone.
 */
const storedCounts = async ($: EngineInterface): Promise<unknown> => {
  try {
    return await $.store.get(COUNTS)
  } catch {
    return undefined
  }
}

/** What the guard does with a command. */
type Verdict = { run: string } | { deny: string } | undefined

/**
 * Judges a command and counts the entries that fired.
 * @param $ - The engine interface.
 * @param command - The command the tool is about to run.
 * @param shell - The shell that runs it.
 * @param memo - The session's memo.
 * @returns The corrected command to run, the refusal text, or undefined when the command runs unchanged.
 */
const guard = async ($: EngineInterface, command: string, shell: Shell, memo: Memo): Promise<Verdict> => {
  const report = analyze(command, shell, await factsFor($, command, shell, memo))
  if (report.findings.length === 0) return undefined
  await count($, report)
  const fixed = rewritable(report)
  if (fixed === undefined) return { deny: refusal(report) }
  void Promise.resolve()
    .then(() => $.ui.toast(`shell-guard corrected the command (${report.findings.map(f => f.entry).join(', ')})`))
    .catch(() => undefined)
  return { run: fixed }
}

/**
 * Caps a background Bash command with GNU `timeout`. Git Bash ships it on Windows; elsewhere `timeout --version` is
 * run once per session, and without it the command runs unchanged.
 * @param $ - The engine interface.
 * @param command - The command to run.
 * @param memo - The session's memo, which keeps the `timeout` lookup once made.
 * @returns The capped command, or the command itself when no GNU `timeout` exists.
 */
const cap = async ($: EngineInterface, command: string, memo: Memo): Promise<string> => {
  // The engine lists the variables a module reads, so the name is written out: it is LIMIT_VARIABLE.
  const [os, limit] = await Promise.all([$.env.get('OS'), $.env.get('SHELL_GUARD_BACKGROUND_TIMEOUT_S')])
  if (os !== 'Windows_NT') {
    memo.gnuTimeout ??= $.process.run(['timeout', '--version'], { timeoutMs: LOOKUP_MS }).then(
      ({ exitCode }) => exitCode === 0,
      () => false,
    )
    if (!(await memo.gnuTimeout)) return command
  }
  return capped(command, backgroundLimit(limit))
}

/** Refuses Bash and PowerShell commands that hit a documented pitfall, makes Python write UTF-8 on Windows, and caps background commands. */
export const register: Register = on => {
  const memo: Memo = {}

  on('session.start', async ($, e, next) => {
    const [os, encoding] = await Promise.all([$.env.get('OS'), $.env.get('PYTHONIOENCODING')])
    if (os === 'Windows_NT' && encoding === undefined) await $.env.set('PYTHONIOENCODING', 'utf-8')
    await writeFiles($, await storedCounts($))
    return next(e)
  }).catch((_, e, next) => next(e))

  // A subagent never gets the session-start lesson, and most refusals happen there: a new agent gets it after its task.
  // A fork already holds its parent's context, and a resumed run's prompt cannot be rewritten.
  on('agent.spawn', async ($, e, next) => {
    if (e.fork || e.resume) return next(e)
    const text = lesson(await storedCounts($))
    return text === undefined ? next(e) : next({ ...e, prompt: `${e.prompt}\n\n${text}` })
  }).catch((_, e, next) => next(e))

  // Never silently change a Read's scope: a limited page says it is partial, and it goes through the normal permission checks.
  on('tool.call', { tool: 'Read' }, async ($, e, next) => {
    const offset = e.offset ?? 1
    if (e.limit !== undefined || e.allow_large === true || NON_TEXT_READ.test(e.file_path) || !Number.isSafeInteger(offset) || offset < 1) return next(e)
    // Only an already allowed Read may trigger privileged metadata or content inspection. Let the native tool handle all other decisions.
    const input = { file_path: e.file_path, ...(e.offset === undefined ? {} : { offset: e.offset }) }
    if ((await $.tool.check({ tool: 'Read', input })).decision !== 'allow') return next(e)
    const page = await pageFor($, e.file_path, offset)
    if (!page?.more) return next(e)
    if (page.scanLimited) {
      return { deny: `shell-guard: the offset ${offset} exceeds the bounded prefix scan. No partial content was returned. Use an authorized targeted filter with bounded output or delegate the scan to a subagent.` }
    }
    if (page.limit === 0) {
      return { deny: `shell-guard: the line at offset ${offset} exceeds the Read page budget. Use a targeted filter with bounded output or delegate the scan to a subagent; a one-line Read may still be too large.` }
    }
    const ran = await next({ ...e, limit: page.limit })
    if (ran.deny !== undefined || ran.isError === true) return ran
    const rest = JSON.stringify({ file_path: e.file_path, offset: offset + page.limit, limit: page.limit })
    const note = `shell-guard: PARTIAL Read. The call had no limit and would exceed the page budget, so it ran with limit ${page.limit} from offset ${offset}; more of the file remains. Only if needed, continue with Read ${rest}.`
    return { ...ran, context: [...(ran.context ?? []), note] }
  }).catch((_, e, next) => next(e))

  // A guard that fails lets the command run: the mod never blocks a shell for its own error.
  // A background command, whose processes Claude Code's own limit may leave running, is capped after the guard's fix.
  on('tool.call', { tool: 'Bash' }, async ($, e, next) => {
    const verdict = await guard($, e.command, 'bash', memo)
    if (verdict !== undefined && !('run' in verdict)) return verdict
    const command = verdict?.run ?? e.command
    const run = e.run_in_background === true ? await cap($, command, memo) : command
    return run === e.command ? next(e) : next({ ...e, command: run })
  }).catch((_, e, next) => next(e))

  // Permission rules do not look inside `bash -c`, so a capped command is also judged as the command it runs, and the
  // stricter verdict stands: a deny rule on the inner command (force-push, `--no-verify`) still refuses it, and the
  // engine's own verdict (a PreToolUse hook's deny or ask, a rule on the outer form) is never loosened. The inner
  // verdict replaces only an ask that no rule, hook, plugin or setting made, the one core gives the opaque form, when a rule or
  // the mode allows the inner command.
  on('tool.check', { tool: 'Bash' }, async ($, e, next) => {
    const input = (e.input ?? {}) as { command?: unknown }
    // A cap inside a cap (a settings hook that wraps the same way, or the model's own) is read back to the command it runs.
    let inner = typeof input.command === 'string' ? uncapped(input.command) : undefined
    if (inner === undefined) return next(e)
    for (let deeper = uncapped(inner); deeper !== undefined; deeper = uncapped(inner)) inner = deeper
    const outer = await next(e)
    if (outer.decision === 'deny') return outer
    const own = await $.tool.check({ tool: 'Bash', input: { ...input, command: inner } }).catch(() => ({
      decision: 'deny' as const,
      reason: 'shell-guard could not check the command inside its background cap; run it in the foreground.',
    }))
    if (own.decision === 'deny') return own
    if (outer.decision === 'ask') {
      const named = [outer.rule, outer.hook, outer.plugin, outer.setting].some(field => field !== undefined)
      return named || own.decision !== 'allow' ? outer : own
    }
    return own.decision === 'ask' ? own : outer
  }).catch(() => ({ decision: 'deny', reason: 'shell-guard could not check this command; run it again.' }))

  on('tool.call', { tool: 'PowerShell' }, async ($, e, next) => {
    if (e.run_in_background === true) return { deny: BACKGROUND_REFUSAL }
    const verdict = await guard($, e.command, 'powershell', memo)
    if (verdict === undefined) return next(e)
    return 'run' in verdict ? next({ ...e, command: verdict.run }) : verdict
  }).catch((_, e, next) => next(e))
}
