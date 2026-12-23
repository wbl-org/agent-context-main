# Issue guide

Classification and body template for `github-issue-reporter`. It follows GitHub's model: the organization's issue types say what kind of work an issue is, and a small set of prefixed labels adds what types cannot.

## Repository

File in the repository that owns the faulty file or behavior:

- `wbl-org/agent-context`: scripts, skills, instructions, setup, hooks, checks, mods and workflows.
- `wbl-org/agent-context-logs`: the content and structure of stored plans, run records and indexes.
- `wbl-org/agent-context-ui`: the user interface.

A failing evidence-store script lives in `wbl-org/agent-context` (`area:evidence`), not in the logs repository.

## Type

| Type | Use for |
|---|---|
| `Bug` | A script, command, hook, check or setup step that fails or gives a wrong result; a rule that contradicts another or the code. |
| `Task` | Maintenance: a missing test, stale or duplicated instruction, cleanup, dependency, documentation gap. |
| `Feature` | A new capability or a material improvement of an existing one. |

## Labels

The script adds four labels: one `area:*`, one `priority:*`, `source:agent` and `status:needs-triage`.

Add `--user-input` (label `user-input`) when a person must finish the issue: it needs a decision, a credential or secret, an approval, or an action outside the repository that no agent can take. The issue fixers (New issue fixer and Daily issue fixer) never take an issue with this label, so an issue an agent could fix must not carry it.

| Area | Scope |
|---|---|
| `scripts` | `scripts/**` and their command-line behavior |
| `skills` | `.agents/skills/**`, skill references and bundled scripts |
| `instructions` | `docs/**`, routing, preferences, project instructions |
| `setup` | `setup/**`, skill sync, native settings |
| `ci` | `.github/workflows/**`, git hooks, `run_checks.py` |
| `evidence` | plans, run records, the evidence store and its scripts |
| `ui` | the Agent Context user interface |
| `mods` | `claude-mods/**` and the marketplace |

| Priority | When |
|---|---|
| `high` | Blocks a workflow, loses or corrupts data, or exposes a secret |
| `medium` | Wrong behavior with a workaround |
| `low` | Cosmetic, wording or a minor inefficiency |

## Title

One specific line of 10 to 120 characters that names the component and the symptom, such as `dev_run.py publish fails when the receipt lacks evidence.root`; no prefix such as `[Bug]`, no run ID or date.

## Body template

```markdown
## Problem
<One or two sentences: what is wrong.>

## Reproduction
- Command: `<exact command, secrets and personal paths removed>`
- Observed: <result, with an excerpt of at most 20 lines of the error>
- Expected: <correct result>

## Context
- Revision: `<short SHA or tag>`
- Runtime profile and client: `<for example claude-local, Claude desktop>`
- Found while: <the current task in a few words>

## Impact
<Who or what it blocks, and the workaround used if any.>

## Suspected cause or fix
<Files, lines or rule involved; leave out when unknown.>
```

The script appends a footer with the fingerprint, the run ID and the regression note. Keep the body under 20,000 characters.
