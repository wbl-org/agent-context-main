import type { On } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'

import { capped } from '../hooks/background'

const WINDOWS = { OS: 'Windows_NT', PYTHONIOENCODING: 'utf-8' }
const START = { cwd: '/', surface: 'terminal', isInteractive: true } as const
const ENTRY = 'agent-bash-tool-rejects-valid-heredoc.md'

const longHeredoc = (head: string) => `${head} <<'EOF'\n${Array.from({ length: 25 }, (_, k) => `line ${k}`).join('\n')}\nEOF`

let store: Record<string, unknown> = {}

const fakeStore = (on: On) => {
  store = {}
  on('store.get', (_, e) => ({ value: store[e.key] }))
  on('store.set', (_, e) => {
    store[e.key] = e.value
    return { value: undefined }
  })
  on('ui.toast', () => ({ value: undefined }))
}

const machine = (on: On, variables: Record<string, string>, runs: string[][] = [], seen: string[] = []) => {
  const written: [string, string | undefined][] = []
  mock.env(on, variables)
  fakeStore(on)
  on('env.set', (_, e) => {
    written.push([e.name, e.value])
    return { value: {} }
  })
  on('process.run', (_, e) => {
    runs.push([...e.argv])
    return { value: { exitCode: 0, stdout: '', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('tool.call', (_, e) => {
    seen.push((e as { command: string }).command)
    return { result: {} }
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  return written
}

test('a meaning-preserving fix runs the corrected command', async ($, on) => {
  const seen: string[] = []
  machine(on, WINDOWS, [], seen)
  const ran = await $.tool.call({ tool: 'Bash', command: 'python3 x.py' })
  expect(ran.deny).toBeUndefined()
  expect(seen).toEqual(['python x.py'])
})

test('stderr merged into a JSON reader is dropped instead of refused', async ($, on) => {
  const seen: string[] = []
  machine(on, WINDOWS, [], seen)
  const ran = await $.tool.call({ tool: 'Bash', command: 'gh pr list --json number 2>&1 | jq .' })
  expect(ran.deny).toBeUndefined()
  expect(seen[0]).not.toContain('2>&1')
})

test('each finding is counted in the store', async ($, on) => {
  machine(on, WINDOWS)
  await $.tool.call({ tool: 'Bash', command: longHeredoc('cat > notes.md') })
  expect(store.counts).toEqual({ [ENTRY]: 1 })
})

test('a bare environment dump is refused before it runs and counted', async ($, on) => {
  const seen: string[] = []
  machine(on, WINDOWS, [], seen)
  const refused = await $.tool.call({ tool: 'Bash', command: 'env' })
  expect(refused.deny).toContain('environment-dump-leaks-secrets.md')
  expect(seen).toEqual([])
  expect(store.counts).toEqual({ 'environment-dump-leaks-secrets.md': 1 })
  await $.tool.call({ tool: 'Bash', command: 'env | cut -d= -f1' })
  expect(seen).toEqual(['env | cut -d= -f1'])
})

const readCalls = (on: On, size: number, probe: string, exitCode = 0, timeout = false) => {
  const seen: unknown[] = []
  const runs: string[][] = []
  on('tool.check', () => ({ decision: 'allow' }))
  on('fs.stat', () => ({ value: { kind: 'file', size, mtimeMs: 0, isLink: false } }))
  on('process.run', (_, e) => {
    runs.push([...e.argv])
    if (timeout) throw new Error('timeout')
    return { value: { exitCode, stdout: probe, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('tool.call', (_, e) => {
    seen.push(e)
    return { result: {} }
  })
  return { seen, runs }
}

test('a wide implicit Read returns its first page and says where to continue', async ($, on) => {
  const { seen, runs } = readCalls(on, 100000, '{"limit":7,"more":true}')
  const result = await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts', offset: 151 })
  expect(result.deny).toBeUndefined()
  expect(seen[0]).toMatchObject({ file_path: '/repo/big.ts', offset: 151, limit: 7 })
  expect(result.context?.join()).toContain('PARTIAL Read')
  expect(result.context?.join()).toContain('"offset":158,"limit":7')
  expect(runs[0]?.slice(3)).toEqual(['/repo/big.ts', '151', '8000', '150'])
  await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts', offset: 151, limit: 7 })
  expect(seen[1]).toMatchObject({ offset: 151, limit: 7 })
  const continuation = await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts', offset: 158 })
  expect(continuation.context?.join()).toContain('"offset":165,"limit":7')
  expect(runs[1]?.slice(3)).toEqual(['/repo/big.ts', '158', '8000', '150'])
})

test('whole-file print recovery leads to a bounded first page', async ($, on) => {
  const wide = Array.from({ length: 20 }, (_, k) => String(k).padEnd(1000, 'x'))
  const seen: unknown[] = []
  mock.env(on, WINDOWS)
  fakeStore(on)
  on('tool.check', () => ({ decision: 'allow' }))
  on('fs.stat', () => ({ value: { kind: 'file', size: wide.join('\n').length, mtimeMs: 0, isLink: false } }))
  on('process.run', (_, e) => ({
    value: {
      exitCode: 0,
      stdout: e.argv.includes('8000') ? '{"limit":7,"more":true}' : '20019',
      stderr: '',
      isStdoutTruncated: false,
      isStderrTruncated: false,
    },
  }))
  on('tool.call', (_, e) => {
    seen.push(e)
    return { result: {} }
  })
  const refused = await $.tool.call({ tool: 'Bash', command: 'cat /repo/wide.ts' })
  expect(refused.deny).toContain('`offset: 1` and an explicit `limit: 60`')
  expect(refused.deny).not.toContain('limit: 150')
  const implicit = await $.tool.call({ tool: 'Read', file_path: '/repo/wide.ts', offset: 1 })
  expect(seen[0]).toMatchObject({ offset: 1, limit: 7 })
  expect(implicit.context?.join()).toContain('"offset":8,"limit":7')
})

test('a Read that follows the lesson gets content on the first call', async ($, on) => {
  const { seen, runs } = readCalls(on, 100000, '{"limit":7,"more":true}')
  const result = await $.tool.call({ tool: 'Read', file_path: '/repo/big.md', offset: 1, limit: 60 })
  expect(result.deny).toBeUndefined()
  expect(seen).toHaveLength(1)
  expect(seen[0]).toMatchObject({ file_path: '/repo/big.md', offset: 1, limit: 60 })
  expect(result.context).toBeUndefined()
  expect(runs).toEqual([])
})

test('an oversized individual line gives targeted recovery rather than an invalid zero limit', async ($, on) => {
  const { seen } = readCalls(on, 100000, '{"limit":0,"more":true}')
  const result = await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts', offset: 3 })
  expect(result.deny).toContain('line at offset 3')
  expect(result.deny).toContain('bounded output')
  expect(seen).toEqual([])
})

test('a small Read remains unchanged without starting Python', async ($, on) => {
  const { seen, runs } = readCalls(on, 7999, '')
  await $.tool.call({ tool: 'Read', file_path: '/repo/small.ts' })
  expect(seen[0]).not.toHaveProperty('limit')
  expect(runs).toEqual([])
})

test('the partial note keeps the context a Read already carries', async ($, on) => {
  on('tool.call', { tool: 'Read' }, () => ({ result: {}, context: ['earlier note'] }))
  readCalls(on, 100000, '{"limit":7,"more":true}')
  const result = await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts' })
  expect(result.context?.[0]).toBe('earlier note')
  expect(result.context?.[1]).toContain('PARTIAL Read')
})

test('a failed native Read keeps its own error without a partial note', async ($, on) => {
  on('tool.call', { tool: 'Read' }, () => ({ isError: true, result: undefined, text: 'file unreadable' }))
  readCalls(on, 100000, '{"limit":7,"more":true}')
  const result = await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts' })
  expect(result.isError).toBe(true)
  expect(result.text).toBe('file unreadable')
  expect(result.context).toBeUndefined()
})

test('the final page fits and passes unchanged', async ($, on) => {
  const { seen } = readCalls(on, 100000, '{"limit":3,"more":false}')
  const result = await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts', offset: 301 })
  expect(result.deny).toBeUndefined()
  expect(seen[0]).toMatchObject({ offset: 301 })
  expect(seen[0]).not.toHaveProperty('limit')
})

test('an explicitly limited or allowed large Read remains unchanged without probing', async ($, on) => {
  const { seen, runs } = readCalls(on, 1000000, '')
  await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts', offset: 3, limit: 20 })
  expect(seen[0]).toMatchObject({ offset: 3, limit: 20 })
  await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts', allow_large: true })
  expect(seen[1]).not.toHaveProperty('limit')
  expect(runs).toEqual([])
})

test('a specialized Read remains unchanged without probing', async ($, on) => {
  const { seen, runs } = readCalls(on, 1000000, '')
  for (const file_path of ['/repo/report.PDF', '/repo/image.png', '/repo/notebook.ipynb']) {
    await $.tool.call({ tool: 'Read', file_path })
  }
  for (const call of seen) expect(call).not.toHaveProperty('limit')
  expect(seen).toHaveLength(3)
  expect(runs).toEqual([])
})

test('a failed Read probe leaves the call unchanged', async ($, on) => {
  const { seen } = readCalls(on, 100000, '', 1)
  await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts' })
  expect(seen[0]).not.toHaveProperty('limit')
})

test('a timed-out Read probe leaves the call unchanged', async ($, on) => {
  const { seen } = readCalls(on, 100000, '', 0, true)
  await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts' })
  expect(seen[0]).not.toHaveProperty('limit')
})

test('a denied implicit Read does not inspect metadata or content', async ($, on) => {
  const calls: string[] = []
  on('tool.check', () => {
    calls.push('check')
    return { decision: 'deny' }
  })
  on('fs.stat', () => {
    calls.push('stat')
    throw new Error('unexpected stat')
  })
  on('process.run', () => {
    calls.push('probe')
    throw new Error('unexpected probe')
  })
  on('tool.call', () => {
    calls.push('native')
    return { result: {} }
  })
  const result = await $.tool.call({ tool: 'Read', file_path: '/repo/private.ts', offset: 3 })
  // The engine applies the same denial to the call itself, so the native tool never runs and no file is inspected.
  expect(result.isError).toBe(true)
  expect(calls).not.toContain('stat')
  expect(calls).not.toContain('probe')
  expect(calls).not.toContain('native')
  expect(calls[0]).toBe('check')
})

test('an unavailable permission check leaves authorization to the native Read', async ($, on) => {
  const calls: string[] = []
  on('tool.check', () => { throw new Error('unavailable') })
  on('fs.stat', () => {
    calls.push('stat')
    throw new Error('unexpected stat')
  })
  on('process.run', () => {
    calls.push('probe')
    throw new Error('unexpected probe')
  })
  on('tool.call', () => ({ deny: 'permission denied' }))
  const result = await $.tool.call({ tool: 'Read', file_path: '/repo/private.ts' })
  expect(result.deny).toBe('permission denied')
  expect(calls).toEqual([])
})

test('an authorized page probe follows the exact Read permission check', async ($, on) => {
  const calls: string[] = []
  on('tool.check', (_, e) => {
    calls.push('check')
    expect(e.tool).toBe('Read')
    expect(e.input).toMatchObject({ file_path: '/repo/big.ts', offset: 8 })
    return { decision: 'allow' }
  })
  on('fs.stat', () => {
    calls.push('stat')
    return { value: { kind: 'file', size: 100000, mtimeMs: 0, isLink: false } }
  })
  on('process.run', () => {
    calls.push('probe')
    return { value: { exitCode: 0, stdout: '{"limit":7,"more":true}', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('tool.call', () => ({ result: {} }))
  const result = await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts', offset: 8 })
  expect(result.context?.join()).toContain('"offset":15,"limit":7')
  expect(calls.slice(0, 3)).toEqual(['check', 'stat', 'probe'])
  expect(calls.filter(call => call !== 'check')).toEqual(['stat', 'probe'])
})

test('a prefix scan beyond the work budget gives bounded recovery rather than an unbounded Read', async ($, on) => {
  const { seen } = readCalls(on, 10000000, '{"limit":0,"more":true,"scanLimited":true}')
  const result = await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts', offset: 1000000 })
  expect(result.deny).toContain('bounded prefix scan')
  expect(result.deny).toContain('No partial content was returned')
  expect(seen).toEqual([])
})

test('an explicit retry does not override a downstream permission denial', async ($, on) => {
  on('tool.call', { tool: 'Read' }, () => ({ deny: 'permission denied' }))
  const result = await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts', offset: 1, limit: 7 })
  expect(result.deny).toBe('permission denied')
})

test('a native denial of the limited page is kept without a partial note', async ($, on) => {
  const seen: unknown[] = []
  on('tool.check', () => ({ decision: 'allow' }))
  on('fs.stat', () => ({ value: { kind: 'file', size: 100000, mtimeMs: 0, isLink: false } }))
  on('process.run', () => ({
    value: { exitCode: 0, stdout: '{"limit":7,"more":true}', stderr: '', isStdoutTruncated: false, isStderrTruncated: false },
  }))
  on('tool.call', (_, e) => {
    seen.push(e)
    return { deny: 'permission denied' }
  })
  const result = await $.tool.call({ tool: 'Read', file_path: '/repo/big.ts' })
  expect(result.deny).toBe('permission denied')
  expect(result.context).toBeUndefined()
  expect(seen).toHaveLength(1)
  expect(seen[0]).toMatchObject({ file_path: '/repo/big.ts', limit: 7 })
})

const lessonFiles = (on: On) => {
  const files: Record<string, string> = {}
  // The engine hands the path on with the platform's separators.
  on('fs.write', (_, e) => {
    files[e.path.replace(/\\/g, '/')] = e.text
    return { value: undefined }
  })
  return files
}

// The engine reads a path as the host does: `C:\Users\me` is relative on a
// POSIX host, so the home is absolute on whichever host runs the tests (the
// sandbox has no `process`; `import.meta.dir` carries a drive only on Windows).
const onWindows = /^[A-Za-z]:/.test((import.meta as { dir?: string }).dir ?? '')
const USER_HOME = onWindows ? 'C:\\Users\\me' : '/home/me'
const HOME_ROOT = USER_HOME.replace(/\\/g, '/')
const HOME = { ...WINDOWS, USERPROFILE: USER_HOME }
const LESSON_PATH = `${HOME_ROOT}/.agents/shell-guard.lesson.txt`

test('session start writes the most frequent pitfalls for the settings hook', async ($, on) => {
  machine(on, HOME)
  const files = lessonFiles(on)
  await $.session.start(START)
  expect(files[LESSON_PATH]).toContain('common-problems/agent-bash-tool-rejects-valid-heredoc.md')
})

test('a counted finding rewrites the lesson', async ($, on) => {
  machine(on, { OS: 'Windows_NT', USERPROFILE: USER_HOME })
  const files = lessonFiles(on)
  await $.tool.call({ tool: 'Bash', command: 'python x.py | head' })
  expect(files[LESSON_PATH]).toContain('common-problems/python-piped-output-cp1252.md')
})

const COUNTS_PATH = `${HOME_ROOT}/.agents/shell-guard.counts.json`

test('a counted finding mirrors the stored counts, without the seeds, for the health report', async ($, on) => {
  machine(on, HOME)
  const files = lessonFiles(on)
  await $.tool.call({ tool: 'Bash', command: longHeredoc('cat > notes.md') })
  expect(JSON.parse(files[COUNTS_PATH] ?? 'null')).toEqual({ schemaVersion: 1, counts: { [ENTRY]: 1 } })
})

test('session start mirrors the counts already stored', async ($, on) => {
  machine(on, HOME)
  store.counts = { 'stderr-merged-into-json-output.md': 3 }
  const files = lessonFiles(on)
  await $.session.start(START)
  expect(JSON.parse(files[COUNTS_PATH] ?? 'null')).toEqual({ schemaVersion: 1, counts: { 'stderr-merged-into-json-output.md': 3 } })
})

test('a failing lesson write still mirrors the counts', async ($, on) => {
  machine(on, HOME)
  const files: Record<string, string> = {}
  on('fs.write', (_, e) => {
    const path = e.path.replace(/\\/g, '/')
    if (path.endsWith('.lesson.txt')) throw new Error('locked')
    files[path] = e.text
    return { value: undefined }
  })
  await $.session.start(START)
  expect(JSON.parse(files[COUNTS_PATH] ?? 'null')).toEqual({ schemaVersion: 1, counts: {} })
})

test('a failing lesson write lets session start finish', async ($, on) => {
  const written = machine(on, { OS: 'Windows_NT', USERPROFILE: 'C:\\Users\\me' })
  on('fs.write', () => {
    throw new Error('disk full')
  })
  await $.session.start(START)
  expect(written).toEqual([['PYTHONIOENCODING', 'utf-8']])
})

const brokenStore = (on: On, seen: string[] = [], variables: Record<string, string> = {}) => {
  mock.env(on, { ...WINDOWS, ...variables })
  on('store.get', () => {
    throw new Error('store down')
  })
  on('store.set', () => {
    throw new Error('store down')
  })
  on('ui.toast', () => ({ value: undefined }))
  on('process.run', () => ({ value: { exitCode: 1, stdout: '', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }))
  on('tool.call', (_, e) => {
    seen.push((e as { command: string }).command)
    return { result: {} }
  })
}

test('a failing store still refuses the command', async ($, on) => {
  brokenStore(on)
  const ran = await $.tool.call({ tool: 'Bash', command: longHeredoc('cat > notes.md') })
  expect(ran.deny).toContain(ENTRY)
})

test('a failing store still runs the corrected command', async ($, on) => {
  const seen: string[] = []
  brokenStore(on, seen)
  await $.tool.call({ tool: 'Bash', command: 'python3 x.py' })
  expect(seen).toEqual(['python x.py'])
})

test('a failing store still writes the seeded pitfalls', async ($, on) => {
  brokenStore(on, [], { USERPROFILE: USER_HOME })
  const files = lessonFiles(on)
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  await $.session.start(START)
  expect(files[LESSON_PATH]).toContain('common-problems/agent-bash-tool-rejects-valid-heredoc.md')
})

test('a mixed report with a refused entry is refused', async ($, on) => {
  const seen: string[] = []
  machine(on, WINDOWS, [], seen)
  const ran = await $.tool.call({ tool: 'Bash', command: longHeredoc('python3 x.py') })
  expect(ran.deny).toContain(ENTRY)
  expect(seen).toEqual([])
})

test('a large file printed whole is refused once its size is read', async ($, on) => {
  const runs: string[][] = []
  mock.env(on, WINDOWS)
  fakeStore(on)
  on('process.run', (_, e) => {
    runs.push([...e.argv])
    return { value: { exitCode: 0, stdout: '9000\n12\n', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('tool.call', () => ({ result: {} }))
  const ran = await $.tool.call({ tool: 'Bash', command: 'cat /c/repo/big.ts small.ts' })
  expect(ran.deny).toContain('common-problems/large-file-printed-through-a-shell.md')
  expect(runs[0]?.slice(0, 2)).toEqual(['python', '-c'])
  expect(runs[0]?.slice(3)).toEqual(['c:/repo/big.ts', 'small.ts'])
})

test('the size lookup runs in the session folder', async ($, on) => {
  const inits: unknown[] = []
  mock.env(on, WINDOWS)
  fakeStore(on)
  on('session.cwd', () => ({ value: 'C:/repo' }))
  on('process.run', (_, e) => {
    inits.push(e.init?.cwd)
    return { value: { exitCode: 0, stdout: '12\n', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('tool.call', () => ({ result: {} }))
  await $.tool.call({ tool: 'Bash', command: 'cat small.ts' })
  expect(inits).toEqual(['C:/repo'])
})

test('a failed size lookup lets the print run', async ($, on) => {
  mock.env(on, WINDOWS)
  on('process.run', () => ({ value: { exitCode: 1, stdout: '', stderr: 'no python', isStdoutTruncated: false, isStderrTruncated: false } }))
  on('tool.call', () => ({ result: {} }))
  const ran = await $.tool.call({ tool: 'Bash', command: 'cat big.ts' })
  expect(ran.deny).toBeUndefined()
})

test('a command that prints no file looks nothing up', async ($, on) => {
  const runs: string[][] = []
  machine(on, WINDOWS, runs)
  await $.tool.call({ tool: 'Bash', command: 'git status' })
  expect(runs).toEqual([])
})

test('a valid command runs', async ($, on) => {
  machine(on, WINDOWS)
  const ran = await $.tool.call({ tool: 'Bash', command: 'python x.py | head -n 5' })
  expect(ran.deny).toBeUndefined()
  expect(ran.result).toEqual({})
})

test('the marker lets a refused command run', async ($, on) => {
  machine(on, WINDOWS)
  const ran = await $.tool.call({ tool: 'Bash', command: 'python3 x.py # shell-guard: allow' })
  expect(ran.deny).toBeUndefined()
})

test('the python3 lookup runs where.exe from System32', async ($, on) => {
  const runs: string[][] = []
  machine(on, { ...WINDOWS, SystemRoot: 'D:\\Windows' }, runs)
  await $.tool.call({ tool: 'Bash', command: 'python3 x.py' })
  expect(runs).toEqual([['D:\\Windows\\System32\\where.exe', 'python3']])
})

const python3Lookup = (on: On, stdout: string, exitCode = 0, runs: string[][] = [], seen: string[] = []) => {
  mock.env(on, WINDOWS)
  fakeStore(on)
  on('process.run', (_, e) => {
    runs.push([...e.argv])
    return { value: { exitCode, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('tool.call', (_, e) => {
    seen.push((e as { command: string }).command)
    return { result: {} }
  })
}

test('python3 runs when a real interpreter is on the PATH', async ($, on) => {
  const runs: string[][] = []
  python3Lookup(on, 'C:\\Python312\\python3.exe\r\n', 0, runs)
  const ran = await $.tool.call({ tool: 'Bash', command: 'python3 x.py' })
  expect(ran.deny).toBeUndefined()
  expect(runs).toEqual([['C:\\Windows\\System32\\where.exe', 'python3']])
})

test('python3 is corrected when only the Store alias answers', async ($, on) => {
  const seen: string[] = []
  python3Lookup(on, 'C:\\Users\\me\\AppData\\Local\\Microsoft\\WindowsApps\\python3.exe\r\n', 0, [], seen)
  await $.tool.call({ tool: 'Bash', command: 'python3 x.py' })
  expect(seen).toEqual(['python x.py'])
})

test('python3 is corrected when the lookup finds nothing', async ($, on) => {
  const seen: string[] = []
  python3Lookup(on, '', 1, [], seen)
  await $.tool.call({ tool: 'Bash', command: 'python3 x.py' })
  expect(seen).toEqual(['python x.py'])
})

test('a command without python3 looks nothing up for it', async ($, on) => {
  const runs: string[][] = []
  python3Lookup(on, 'C:\\Python312\\python3.exe\r\n', 0, runs)
  await $.tool.call({ tool: 'Bash', command: 'git status' })
  expect(runs).toEqual([])
})

test('the PowerShell tool gets the same guard', async ($, on) => {
  const seen: string[] = []
  machine(on, WINDOWS, [], seen)
  const ran = await $.tool.call({ tool: 'PowerShell', command: 'python3 x.py' })
  expect(ran.deny).toBeUndefined()
  expect(seen).toEqual(['python x.py'])
})

test('session start makes Python write UTF-8 on Windows', async ($, on) => {
  const written = machine(on, { OS: 'Windows_NT' })
  await $.session.start(START)
  expect(written).toEqual([['PYTHONIOENCODING', 'utf-8']])
})

test('session start keeps a value already set', async ($, on) => {
  const written = machine(on, WINDOWS)
  await $.session.start(START)
  expect(written).toEqual([])
})

test('session start leaves other systems alone', async ($, on) => {
  const written = machine(on, {})
  await $.session.start(START)
  expect(written).toEqual([])
})

test('a guard that fails lets the command run', async ($, on) => {
  on('env.get', () => {
    throw new Error('unreadable')
  })
  on('tool.call', () => ({ result: {} }))
  const ran = await $.tool.call({ tool: 'Bash', command: 'python3 x.py' })
  expect(ran.deny).toBeUndefined()
})

const spawned = (on: On) => {
  const prompts: string[] = []
  fakeStore(on)
  on('agent.spawn', (_, e) => {
    prompts.push(e.prompt)
    return { model: 'test-model', agentId: 'agent-1' }
  })
  return prompts
}

const spawn = (prompt: string) =>
  ({
    tool_use_id: 'toolu_1',
    prompt,
    description: 'Search',
    subagentType: 'general-purpose',
    provider: { plugin: 'engine', tier: 'core' },
    parentModel: 'parent-model',
    background: false,
    fork: false,
  }) as const

test('a new subagent gets the lesson after its task', async ($, on) => {
  const prompts = spawned(on)
  await $.agent.spawn(spawn('Find the callers.'))
  expect(prompts[0]?.startsWith('Find the callers.\n\nshell-guard:')).toBe(true)
  expect(prompts[0]).toContain('common-problems/large-file-printed-through-a-shell.md')
})

test('a subagent lesson follows the stored counts', async ($, on) => {
  const prompts = spawned(on)
  store.counts = { 'python-piped-output-cp1252.md': 500 }
  await $.agent.spawn(spawn('Run it.'))
  expect(prompts[0]).toContain('common-problems/python-piped-output-cp1252.md')
})

test('a fork keeps its prompt', async ($, on) => {
  const prompts = spawned(on)
  await $.agent.spawn({ ...spawn('Go on.'), fork: true, subagentType: 'fork' })
  expect(prompts).toEqual(['Go on.'])
})

const CAP = 'timeout -k 30 7200 bash -c '

const allowAll = (on: On) => on('tool.check', () => ({ decision: 'allow' }))

test('a background Bash command runs under timeout', async ($, on) => {
  const seen: string[] = []
  machine(on, WINDOWS, [], seen)
  allowAll(on)
  const ran = await $.tool.call({ tool: 'Bash', command: 'npm test', run_in_background: true })
  expect(ran.deny).toBeUndefined()
  expect(seen).toEqual([`${CAP}'npm test'`])
})

test('a background command with its own timeout is capped too', async ($, on) => {
  const seen: string[] = []
  machine(on, WINDOWS, [], seen)
  allowAll(on)
  await $.tool.call({ tool: 'Bash', command: 'timeout 99999 npm test', run_in_background: true })
  expect(seen).toEqual([`${CAP}'timeout 99999 npm test'`])
})

test('an already capped background command runs as submitted, so a call re-issued after an auto mode refusal matches its review', async ($, on) => {
  const seen: string[] = []
  machine(on, WINDOWS, [], seen)
  allowAll(on)
  const capped7200 = `${CAP}'npm test'`
  const capped60 = "timeout -k 30 60 bash -c 'npm test'"
  await $.tool.call({ tool: 'Bash', command: capped7200, run_in_background: true })
  await $.tool.call({ tool: 'Bash', command: capped60, run_in_background: true })
  await $.tool.call({ tool: 'Bash', command: "timeout -k 30 99999 bash -c 'npm test'", run_in_background: true })
  expect(seen).toEqual([capped7200, capped60, `${CAP}'timeout -k 30 99999 bash -c '\\''npm test'\\'''`])
})

test('every Bash rewrite is stable when its own output is submitted again', async ($, on) => {
  const seen: string[] = []
  machine(on, { OS: 'Windows_NT' }, [], seen)
  allowAll(on)
  for (const command of ['python3 x.py', 'gh pr list --json number 2>&1 | jq .', 'python x.py | grep ok', "echo 'it''s' && npm test"]) {
    for (const background of [true, false]) {
      seen.length = 0
      await $.tool.call({ tool: 'Bash', command, run_in_background: background })
      const first = seen[0] ?? ''
      await $.tool.call({ tool: 'Bash', command: first, run_in_background: background })
      expect(seen).toEqual([first, first])
    }
  }
  expect(store.counts).toMatchObject({ 'python-piped-output-cp1252.md': 2, 'windows-python3-store-alias.md': 2, 'stderr-merged-into-json-output.md': 2 })
})

test('a background command gets the guard fix, then the cap', async ($, on) => {
  const seen: string[] = []
  machine(on, WINDOWS, [], seen)
  allowAll(on)
  await $.tool.call({ tool: 'Bash', command: 'python3 x.py', run_in_background: true })
  expect(seen).toEqual([`${CAP}'python x.py'`])
})

test('a refused background command stays refused', async ($, on) => {
  const seen: string[] = []
  machine(on, WINDOWS, [], seen)
  const ran = await $.tool.call({ tool: 'Bash', command: longHeredoc('cat > notes.md'), run_in_background: true })
  expect(ran.deny).toContain(ENTRY)
  expect(seen).toEqual([])
})

test('a foreground command is not capped', async ($, on) => {
  const seen: string[] = []
  machine(on, WINDOWS, [], seen)
  await $.tool.call({ tool: 'Bash', command: 'npm test', run_in_background: false })
  await $.tool.call({ tool: 'Bash', command: 'npm test' })
  expect(seen).toEqual(['npm test', 'npm test'])
})

test('the limit follows SHELL_GUARD_BACKGROUND_TIMEOUT_S', async ($, on) => {
  const seen: string[] = []
  machine(on, { ...WINDOWS, SHELL_GUARD_BACKGROUND_TIMEOUT_S: '60' }, [], seen)
  allowAll(on)
  await $.tool.call({ tool: 'Bash', command: 'npm test', run_in_background: true })
  expect(seen).toEqual([`timeout -k 30 60 bash -c 'npm test'`])
})

test('outside Windows, GNU timeout is looked up once and used', async ($, on) => {
  const runs: string[][] = []
  const seen: string[] = []
  machine(on, {}, runs, seen)
  allowAll(on)
  await $.tool.call({ tool: 'Bash', command: 'npm test', run_in_background: true })
  await $.tool.call({ tool: 'Bash', command: 'npm run build', run_in_background: true })
  expect(seen).toEqual([`${CAP}'npm test'`, `${CAP}'npm run build'`])
  expect(runs.filter(argv => argv[0] === 'timeout')).toEqual([['timeout', '--version']])
})

test('without GNU timeout, a background command runs unchanged', async ($, on) => {
  const seen: string[] = []
  mock.env(on, {})
  fakeStore(on)
  on('process.run', () => ({ value: { exitCode: 127, stdout: '', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }))
  on('tool.call', (_, e) => {
    seen.push((e as { command: string }).command)
    return { result: {} }
  })
  await $.tool.call({ tool: 'Bash', command: 'npm test', run_in_background: true })
  expect(seen).toEqual(['npm test'])
})

type Verdict = { decision: 'allow' | 'ask' | 'deny'; reason?: string; hook?: string; rule?: string; setting?: string }

const rules = (on: On, asked: string[] = [], outer?: Verdict) => {
  on('tool.check', (_, e) => {
    const command = String((e.input as { command?: unknown }).command)
    asked.push(command)
    if (outer !== undefined && command.startsWith('timeout -k 30 ')) return outer
    if (command.startsWith('git push --force')) return { decision: 'deny', reason: 'force-push is never authorized' }
    return { decision: command.startsWith('npm ') ? 'allow' : 'ask' }
  })
  return asked
}

test('a capped command is judged by the command it runs', async ($, on) => {
  machine(on, WINDOWS)
  const asked = rules(on)
  const push = `${CAP}'git push --force origin x'`
  const denied = await $.tool.check({ tool: 'Bash', input: { command: push, run_in_background: true } })
  expect(denied.decision).toBe('deny')
  const allowed = await $.tool.check({ tool: 'Bash', input: { command: `${CAP}'npm test'` } })
  expect(allowed.decision).toBe('allow')
  expect(asked).toEqual([push, 'git push --force origin x', `${CAP}'npm test'`, 'npm test'])
})

test('a capped command the inner rules do not settle keeps the engine ask', async ($, on) => {
  machine(on, WINDOWS)
  rules(on)
  const verdict = await $.tool.check({ tool: 'Bash', input: { command: `${CAP}'make all'` } })
  expect(verdict.decision).toBe('ask')
})

test('a PreToolUse deny or ask on a capped command is never loosened', async ($, on) => {
  machine(on, WINDOWS)
  const asked = rules(on, [], { decision: 'deny', reason: 'no rm -rf', hook: 'PreToolUse' })
  const denied = await $.tool.check({ tool: 'Bash', input: { command: `${CAP}'npm run clean'` } })
  expect(denied).toEqual({ decision: 'deny', reason: 'no rm -rf', hook: 'PreToolUse' })
  expect(asked).toEqual([`${CAP}'npm run clean'`])
})

test('a PreToolUse ask on a capped command stands over an inner allow', async ($, on) => {
  machine(on, WINDOWS)
  rules(on, [], { decision: 'ask', reason: 'confirm', hook: 'PreToolUse' })
  const verdict = await $.tool.check({ tool: 'Bash', input: { command: `${CAP}'npm test'` } })
  expect(verdict.decision).toBe('ask')
  expect(verdict.reason).toBe('confirm')
})

test('an ask rule on the outer form stands over an inner allow', async ($, on) => {
  machine(on, WINDOWS)
  rules(on, [], { decision: 'ask', rule: 'Bash(timeout:*)' })
  const verdict = await $.tool.check({ tool: 'Bash', input: { command: `${CAP}'npm test'` } })
  expect(verdict.decision).toBe('ask')
  expect(verdict.rule).toBe('Bash(timeout:*)')
})

test('a setting ask on the outer form stands over an inner allow', async ($, on) => {
  machine(on, WINDOWS)
  rules(on, [], { decision: 'ask', setting: 'permissions.blockReadsOutsideWorkingDirectories' })
  const verdict = await $.tool.check({ tool: 'Bash', input: { command: `${CAP}'npm test'` } })
  expect(verdict.decision).toBe('ask')
})

test('an outer allow does not lift an inner deny', async ($, on) => {
  machine(on, WINDOWS)
  rules(on, [], { decision: 'allow' })
  const verdict = await $.tool.check({ tool: 'Bash', input: { command: `${CAP}'git push --force origin x'` } })
  expect(verdict.decision).toBe('deny')
})

test('a cap inside a cap is judged by the innermost command', async ($, on) => {
  machine(on, WINDOWS)
  const asked = rules(on)
  const twice = capped(capped('git push --force origin x', 99999), 7200)
  expect(twice.startsWith(`${CAP}'timeout -k 30 99999 bash -c `)).toBe(true)
  expect((await $.tool.check({ tool: 'Bash', input: { command: twice } })).decision).toBe('deny')
  expect(asked).toEqual([twice, 'git push --force origin x'])
})

test('a command that is not capped keeps its own verdict', async ($, on) => {
  machine(on, WINDOWS)
  const asked = rules(on)
  expect((await $.tool.check({ tool: 'Bash', input: { command: 'git push --force' } })).decision).toBe('deny')
  expect((await $.tool.check({ tool: 'Bash', input: { command: "timeout 60 bash -c 'npm test'" } })).decision).toBe('ask')
  expect(asked).toEqual(['git push --force', "timeout 60 bash -c 'npm test'"])
})

test('a capped command whose check fails is refused', async ($, on) => {
  machine(on, WINDOWS)
  on('tool.check', () => {
    throw new Error('rules unreadable')
  })
  const verdict = await $.tool.check({ tool: 'Bash', input: { command: `${CAP}'npm test'` } })
  expect(verdict.decision).toBe('deny')
})

test('a background PowerShell command is refused with the Bash way', async ($, on) => {
  const seen: string[] = []
  machine(on, WINDOWS, [], seen)
  const ran = await $.tool.call({ tool: 'PowerShell', command: 'npm test', run_in_background: true })
  expect(ran.deny).toContain('Bash tool')
  expect(seen).toEqual([])
})

const worktreeMachine = (on: On, probe: { exitCode: number; stdout: string } | 'throws', variables: Record<string, string> = WINDOWS) => {
  const runs: string[][] = []
  const seen: string[] = []
  mock.env(on, variables)
  fakeStore(on)
  on('session.cwd', () => ({ value: 'C:/repo' }))
  on('process.run', (_, e) => {
    runs.push([...e.argv])
    if (probe === 'throws') throw new Error('timeout')
    return { value: { ...probe, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('tool.call', (_, e) => {
    seen.push((e as { command: string }).command)
    return { result: {} }
  })
  return { runs, seen }
}

test('a worktree removal through an outside link is refused, and only the worktree is walked', async ($, on) => {
  const { runs, seen } = worktreeMachine(on, { exitCode: 0, stdout: '{"c:/wt/a":{"links":["c:/wt/a/node_modules"],"cut":false}}' })
  const refused = await $.tool.call({ tool: 'Bash', command: 'git worktree remove /c/wt/a' })
  expect(refused.deny).toContain('git-worktree-remove-follows-junction.md')
  expect(refused.deny).toContain('cmd //c rmdir "c:\\wt\\a\\node_modules"')
  expect(seen).toEqual([])
  expect(runs).toHaveLength(1)
  expect(runs[0]?.slice(3)).toEqual(['7', 'c:/wt/a'])
  expect(store.counts).toEqual({ 'git-worktree-remove-follows-junction.md': 1 })
})

test('the PowerShell removal of the same worktree is refused with the PowerShell form', async ($, on) => {
  worktreeMachine(on, { exitCode: 0, stdout: '{"C:/wt/a":{"links":["C:/wt/a/node_modules"],"cut":false}}' })
  const refused = await $.tool.call({ tool: 'PowerShell', command: 'git worktree remove C:/wt/a' })
  expect(refused.deny).toContain('cmd /c rmdir "C:\\wt\\a\\node_modules"')
})

test('a worktree without outside links is removed, and no walk runs for other commands or systems', async ($, on) => {
  const { runs, seen } = worktreeMachine(on, { exitCode: 0, stdout: '{"C:/wt/a":{"links":[],"cut":false}}' })
  await $.tool.call({ tool: 'Bash', command: 'git worktree remove C:/wt/a' })
  await $.tool.call({ tool: 'Bash', command: 'git worktree list' })
  expect(seen).toEqual(['git worktree remove C:/wt/a', 'git worktree list'])
  expect(runs).toHaveLength(1)
})

test('a walk cut short at its deadline still refuses and says the list may be incomplete', async ($, on) => {
  worktreeMachine(on, { exitCode: 0, stdout: '{"C:/wt/a":{"links":["C:/wt/a/node_modules"],"cut":true}}' })
  const refused = await $.tool.call({ tool: 'Bash', command: 'git worktree remove C:/wt/a' })
  expect(refused.deny).toContain('cmd //c rmdir "C:\\wt\\a\\node_modules"')
  expect(refused.deny).toContain('stopped at its time limit')
  expect(refused.deny).toContain('-Attributes ReparsePoint')
})

test('a complete walk does not claim the list may be incomplete, and mentions tracked links', async ($, on) => {
  worktreeMachine(on, { exitCode: 0, stdout: '{"C:/wt/a":{"links":["C:/wt/a/node_modules"],"cut":false}}' })
  const refused = await $.tool.call({ tool: 'Bash', command: 'git worktree remove C:/wt/a' })
  expect(refused.deny).not.toContain('time limit')
  expect(refused.deny).toContain('120000')
})

test('a walk cut short that found no link lets the removal run', async ($, on) => {
  const { seen } = worktreeMachine(on, { exitCode: 0, stdout: '{"C:/wt/a":{"links":[],"cut":true}}' })
  const ran = await $.tool.call({ tool: 'Bash', command: 'git worktree remove C:/wt/a' })
  expect(ran.deny).toBeUndefined()
  expect(seen).toEqual(['git worktree remove C:/wt/a'])
})

const UNUSABLE_WALKS = [
  ['times out', 'throws'],
  ['exits 1', { exitCode: 1, stdout: '' }],
  ['is not JSON', { exitCode: 0, stdout: 'not json' }],
  ['names no strings', { exitCode: 0, stdout: '{"C:/wt/a":{"links":[1],"cut":false}}' }],
  ['omits the cut flag', { exitCode: 0, stdout: '{"C:/wt/a":{"links":["C:/wt/a/node_modules"]}}' }],
  ['answers the old shape', { exitCode: 0, stdout: '{"C:/wt/a":["C:/wt/a/node_modules"]}' }],
] as const

for (const [name, probe] of UNUSABLE_WALKS) {
  test(`a walk that ${name} lets the removal run`, async ($, on) => {
    const { seen } = worktreeMachine(on, probe)
    const ran = await $.tool.call({ tool: 'Bash', command: 'git worktree remove C:/wt/a' })
    expect(ran.deny).toBeUndefined()
    expect(seen).toEqual(['git worktree remove C:/wt/a'])
  })
}

test('outside Windows the removal is never walked', async ($, on) => {
  const { runs, seen } = worktreeMachine(on, { exitCode: 0, stdout: '{"/wt/a":{"links":["/wt/a/node_modules"],"cut":false}}' }, { OS: 'Linux' })
  const ran = await $.tool.call({ tool: 'Bash', command: 'git worktree remove /wt/a' })
  expect(ran.deny).toBeUndefined()
  expect(seen).toEqual(['git worktree remove /wt/a'])
  expect(runs).toEqual([])
})

test('a foreground PowerShell command still runs', async ($, on) => {
  const seen: string[] = []
  machine(on, WINDOWS, [], seen)
  const ran = await $.tool.call({ tool: 'PowerShell', command: 'Get-Date' })
  expect(ran.deny).toBeUndefined()
  expect(seen).toEqual(['Get-Date'])
})
