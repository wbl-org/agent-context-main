import { describe, expect, test } from 'claude-code/testing'

import { definitionPaths, pinnedBy, pinnedBySpec, UNPINNED, verdict } from '../hooks/rules'

const BOTH = { model: true, effort: true }

describe('verdict', () => {
  test('a call without model or effort is refused, naming what is missing and the rule', () => {
    const refusal = verdict({ subagent_type: 'Explore' }, UNPINNED)
    expect(refusal).toContain('`model` and `effort`')
    expect(refusal).toContain('`haiku`')
    expect(refusal).toContain('Retry the same call')
    expect(verdict({ model: 'sonnet' }, UNPINNED)).toContain('name its `effort` explicitly')
    expect(verdict({ effort: 'low' }, UNPINNED)).toContain('name its `model` explicitly')
    expect(verdict({ model: ' ', effort: '' }, UNPINNED)).toContain('`model` and `effort`')
  })

  test('a call naming both, or a fork, passes', () => {
    expect(verdict({ model: 'sonnet', effort: 'medium' }, UNPINNED)).toBeUndefined()
    expect(verdict({ subagent_type: 'general-purpose', model: 'haiku', effort: 'low' }, UNPINNED)).toBeUndefined()
    expect(verdict({ subagent_type: 'fork' }, UNPINNED)).toBeUndefined()
  })

  test('a definition that fixes a setting covers it', () => {
    expect(verdict({ subagent_type: 'bounded-roles:reviewer' }, BOTH)).toBeUndefined()
    expect(verdict({ subagent_type: 'x' }, { model: true, effort: false })).toContain('name its `effort` explicitly')
    expect(verdict({ subagent_type: 'x', effort: 'high' }, { model: true, effort: false })).toBeUndefined()
  })
})

describe('definitions', () => {
  test('a definition file with both settings fixes both', () => {
    const reviewer = '---\nname: own-reviewer\ntools: Read, Glob, Grep\nmodel: sonnet\neffort: medium\nmaxTurns: 20\n---\n\nReview only the supplied target.'
    expect(pinnedBy(reviewer)).toEqual(BOTH)
    expect(pinnedBy(reviewer.replace(/\n/g, '\r\n'))).toEqual(BOTH)
    expect(pinnedBy(`\uFEFF${reviewer}`)).toEqual(BOTH)
  })

  test('inherit, blanks, quotes and a body mention are read as they mean', () => {
    expect(pinnedBy('---\nname: a\nmodel: inherit\n---\nbody')).toEqual(UNPINNED)
    expect(pinnedBy('---\nname: a\nmodel: "opus"\neffort:\n---\n')).toEqual({ model: true, effort: false })
    expect(pinnedBy('---\nname: a\n---\nmodel: opus\neffort: high\n')).toEqual(UNPINNED)
    expect(pinnedBy('model: opus\neffort: high\n')).toEqual(UNPINNED)
  })

  test('a registered definition is read by the same rule', () => {
    expect(pinnedBySpec({ model: 'sonnet', effort: 'medium' })).toEqual(BOTH)
    expect(pinnedBySpec({ model: 'sonnet', effort: 8000 })).toEqual(BOTH)
    expect(pinnedBySpec({ model: ' Inherit ', effort: ' ' })).toEqual(UNPINNED)
    expect(pinnedBySpec({ model: '' })).toEqual(UNPINNED)
    expect(pinnedBySpec({})).toEqual(UNPINNED)
  })

  test('only a plain type name is looked up, project scope first', () => {
    expect(definitionPaths('own-reviewer', { cwd: 'C:\\repo\\', home: 'C:\\Users\\me' })).toEqual([
      'C:/repo/.claude/agents/own-reviewer.md',
      'C:/Users/me/.claude/agents/own-reviewer.md',
    ])
    expect(definitionPaths('plugin:agent', { cwd: '/repo' })).toEqual([])
    expect(definitionPaths('../x', { cwd: '/repo' })).toEqual([])
    expect(definitionPaths(undefined, { cwd: '/repo' })).toEqual([])
    expect(definitionPaths('Explore', {})).toEqual([])
  })
})
