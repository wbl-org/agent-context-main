# Bug Fixing Preparation

## Access and target

- Resolve the exact repository, branch, pull request, issue, file, symbol, command, error, reproduction, or acceptance criterion supplied by the user.
- Do not replace an explicit target with a newer-looking branch, PR, or issue.
- Verify available filesystem, repository, connector, runtime, test, and write capabilities before promising an action.
- When a safe partial diagnosis is possible despite missing evidence, continue and label the limitation instead of inventing facts.

## Verified workspace

- Accept a current verified workspace only when the caller provides repository identity, target revision, clean-state, and unfinished-operation evidence.
- Otherwise verify the configured checkout as `docs/runtime-profiles/local-agent-workspace.md` requires.
- Use the verified checkout for repository documentation, source, tests, configuration, schemas, and history. Use connectors for live remote metadata and issue context.
- Do not perform clone, reuse, checkout, branch-switching, clean, reset, stash, or worktree logic in this skill.

## Current implementation plan

- Before editing source, invoke or consult `implementation-planner` according to the active `agent-context` protocol.
- Use the plan only after its target and snapshot have been revalidated against the current workspace and live sources.
- Do not reproduce target-directory precedence, plan schema, freshness fields, storage paths, concurrency rules, or fallback behavior in this skill.
- A plan guides the implementation but never overrides newer user instructions, repository documentation, issue requirements, source code, tests, CI, or runtime evidence.

## Repository and external context

- Read applicable root and path-scoped repository instructions before editing.
- Inspect only the code, tests, callers, contracts, configuration, history, and evidence needed for the defect.
- Use company knowledge when internal product behavior is material.
- Perform targeted public research only when an external technical fact could materially change the diagnosis or implementation. Prefer official or primary sources and generalize private context.

## Branch safety

- Preserve existing history and current user work.
- Do not rebase, reset, amend, squash, force-push, or move a branch backward.
- If unresolved conflicts make the requested change unsafe, report the exact blocker rather than rewriting history.
- Do not change unrelated branches or GitHub metadata.
