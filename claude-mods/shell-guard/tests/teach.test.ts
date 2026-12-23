import { expect, test } from 'claude-code/testing'

import { FINDINGS } from '../hooks/rules'
import { LESSON_SIZE, NOTICES, bump, lesson, rewritable } from '../hooks/teach'

test('only meaning-preserving findings are rewritten', () => {
  expect(rewritable({ findings: [FINDINGS.python3, FINDINGS.stderr], fixed: 'python x.py' })).toBe('python x.py')
  expect(rewritable({ findings: [FINDINGS.python3, FINDINGS.filePrint], fixed: 'x' })).toBeUndefined()
  expect(rewritable({ findings: [FINDINGS.heredoc] })).toBeUndefined()
  expect(rewritable({ findings: [], fixed: 'x' })).toBeUndefined()
})

test('counts add one per finding and drop unreadable values', () => {
  expect(bump({ 'a.md': 2, bad: 'x' }, { findings: [FINDINGS.stderr] })).toEqual({ 'a.md': 2, 'stderr-merged-into-json-output.md': 1 })
  expect(bump(null, { findings: [FINDINGS.stderr, FINDINGS.stderr] })).toEqual({ 'stderr-merged-into-json-output.md': 2 })
})

test('the lesson names the most frequent known entries first', () => {
  const text = lesson({ 'python-piped-output-cp1252.md': 500, 'unknown.md': 999 }) ?? ''
  const lines = text.split('\n').slice(1)
  expect(lines).toHaveLength(LESSON_SIZE)
  expect(lines[0]).toContain('python-piped-output-cp1252.md')
  expect(text).not.toContain('unknown.md')
})

test('each lesson line gives the fix when the rule has one', () => {
  const lines = (lesson({}) ?? '').split('\n').slice(1)
  const heredocLine = lines.find(line => line.includes(FINDINGS.heredoc.entry)) ?? ''
  expect(heredocLine).toContain(`${FINDINGS.heredoc.why} ${FINDINGS.heredoc.advice}`)
  const pythonLine = lines.find(line => line.includes(FINDINGS.python3.entry)) ?? ''
  expect(pythonLine).toBe(`- ${FINDINGS.python3.why} (common-problems/${FINDINGS.python3.entry})`)
})

test('the lesson teaches a client-blocked pitfall that no rule refuses', () => {
  const entry = 'claude-code-foreground-sleep-blocked.md'
  expect(Object.values(FINDINGS).some(f => f.entry === entry)).toBe(false)
  const lines = (lesson({}) ?? '').split('\n').slice(1)
  expect(lines).toContain(`- ${NOTICES[entry]} (common-problems/${entry})`)
  expect(NOTICES[entry]).toContain('run_in_background')
  expect(NOTICES[entry]).toContain('Monitor')
  expect(NOTICES[entry]).toContain('`command`, `description` and `timeout_ms`')
})
