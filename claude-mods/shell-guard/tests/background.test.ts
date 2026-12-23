import { expect, test } from 'claude-code/testing'

import { BACKGROUND_REFUSAL, DEFAULT_LIMIT_S, backgroundLimit, capped, uncapped } from '../hooks/background'

const unquoted = (word: string): string => {
  let text = ''
  for (let k = 0; k < word.length; ) {
    if (word.startsWith("\\'", k)) {
      text += "'"
      k += 2
      continue
    }
    expect(word[k]).toBe("'")
    const end = word.indexOf("'", k + 1)
    expect(end).toBeGreaterThan(k)
    text += word.slice(k + 1, end)
    k = end + 1
  }
  return text
}

const PREFIX = 'timeout -k 30 7200 bash -c '

test('a background command runs under timeout with the default limit', () => {
  expect(capped('npm test', DEFAULT_LIMIT_S)).toBe(`${PREFIX}'npm test'`)
})

test('a command with its own timeout is capped too', () => {
  expect(capped('timeout 99999 npm test', 7200)).toBe(`${PREFIX}'timeout 99999 npm test'`)
})

test('a command already capped within the limit is left as it is, so capping is stable', () => {
  for (const command of [`${PREFIX}'npm test'`, "timeout -k 30 60 bash -c 'npm test'", capped(capped("it's", 99999), 7200)]) {
    expect(capped(command, 7200)).toBe(command)
  }
  const once = capped("echo 'a' | jq .", 7200)
  expect(capped(once, 7200)).toBe(once)
})

test('a command capped above the limit, or not exactly as the cap writes it, is capped again', () => {
  const above = "timeout -k 30 99999 bash -c 'npm test'"
  expect(capped(above, 7200)).toBe(`${PREFIX}'timeout -k 30 99999 bash -c '\\''npm test'\\'''`)
  expect(capped("timeout -k 30 60 bash -c 'a' && git push --force", 7200).startsWith(PREFIX)).toBe(true)
  expect(capped("timeout -k 5 60 bash -c 'a'", 7200).startsWith(PREFIX)).toBe(true)
  expect(capped("timeout -k 30 0 bash -c 'npm test'", 7200)).toBe(`${PREFIX}'timeout -k 30 0 bash -c '\\''npm test'\\'''`)
  expect(capped("timeout -k 30 000 bash -c 'npm test'", 7200).startsWith(PREFIX)).toBe(true)
})

test('quotes, expansions and lines reach bash unchanged', () => {
  const command = `echo "it's ok" && echo $((1+2)) 'a'"b"\nprintf '%s\\n' \`date\``
  const result = capped(command, 7200)
  expect(result.startsWith(PREFIX)).toBe(true)
  expect(unquoted(result.slice(PREFIX.length))).toBe(command)
})

test('uncapped reads back exactly what capped wrapped', () => {
  for (const command of ["it's", "''", 'a\nb # shell-guard: allow', `x='\\'' y`, ''])
    expect(uncapped(capped(command, 60))).toBe(command)
})

test('uncapped ignores any other command', () => {
  expect(uncapped('git push --force')).toBeUndefined()
  expect(uncapped("timeout 60 bash -c 'git push --force'")).toBeUndefined()
  expect(uncapped("timeout -k 30 60 bash -c 'a' && git push --force")).toBeUndefined()
  expect(uncapped("timeout -k 30 60 bash -c 'unterminated")).toBeUndefined()
})

test('the limit is the variable when it is a positive whole number, else the default', () => {
  expect(backgroundLimit('60')).toBe(60)
  expect(backgroundLimit(' 600 ')).toBe(600)
  expect(backgroundLimit(undefined)).toBe(DEFAULT_LIMIT_S)
  expect(backgroundLimit('')).toBe(DEFAULT_LIMIT_S)
  expect(backgroundLimit('0')).toBe(DEFAULT_LIMIT_S)
  expect(backgroundLimit('-5')).toBe(DEFAULT_LIMIT_S)
  expect(backgroundLimit('1.5')).toBe(DEFAULT_LIMIT_S)
  expect(backgroundLimit('abc')).toBe(DEFAULT_LIMIT_S)
  expect(backgroundLimit('99999999999999999999')).toBe(DEFAULT_LIMIT_S)
})

test('the PowerShell refusal names the Bash way', () => {
  expect(BACKGROUND_REFUSAL.startsWith('shell-guard refused')).toBe(true)
  expect(BACKGROUND_REFUSAL).toContain('Bash tool')
  expect(BACKGROUND_REFUSAL).toContain('run_in_background')
})
