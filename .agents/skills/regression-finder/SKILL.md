---
name: regression-finder
description: "Finds regressions a just-implemented change causes in every usage of the changed code: callers, importers, overrides, subclasses, API, SQL, config, event, script and instruction consumers, and covering tests, including local files outside a Git repository (client settings, a local Docker or compose stack). Mandatory after each implementation or correction. Use to check a diff, branch or working tree for regressions introduced by a change; requests to fix an existing regression belong to bug-fixer. Reviews go to pr-reviewer, test cases to test-planner, fixes to the implementation owner."
compatibility: Read access to the target repository checkout; an isolated subagent or a separate CLI session for the analysis.
---

# Regression Finder

## Purpose

Prove that the change of the current task breaks no existing usage. Read the change in detail, find every usage of each changed unit across the whole repository, not only the diff, judge each usage against the new behavior, and return a verdict with `path:line` evidence. Never fix, test-plan, or review here: a found regression goes back to the implementation owner.

Read [references/REGRESSION_ANALYSIS_GUIDE.md](references/REGRESSION_ANALYSIS_GUIDE.md) before the analysis. It holds the behavior-delta checklist, the usage search per kind of unit, the verdict rules, the report template, and the subagent brief.

## Mandatory gate

- Runs after every implementation that makes an executable-behavior change as defined in the regression gate of `docs/development-workflows.md`, in every repository, `wbl-org/agent-context` included, and after every change to local files outside any repository (client settings, a local Docker or compose stack, scripts), where the usage search covers every root the change touches. It runs before `test-planner` and before any review.
- `task-resolver` and `bug-fixer` invoke it before they report their change validated; every other implementer, the test writers included, follows the always-loaded gate of `docs/development-workflows.md`. `review-follow-up` and `gh-fix-ci` reach it through the owner they delegate to. `task-delivery-controller` runs it as its own `regression` stage after `implement` and after every `correct`, and its owners then skip their own pass.
- Exempt only a change with no executable consumer, such as prose documentation that no agent, script, or test reads; record the reason in the run's validation evidence.
- Non-recursive: planning-only, review-only, test-planning, testing-only, publication, and finalization runs trigger it only when they changed target behavior.
- A material change after a passing gate, a correction included, needs a new pass at the new head before testing or review continues.

## Execution context

Run the analysis in a fresh isolated context that never saw the implementation conversation, in this order:

1. An isolated subagent of the current runtime, briefed with the guide's brief.
2. A separate non-interactive CLI session, such as `claude -p` or `codex exec`, in a read-only permission mode.
3. The current context, only when neither exists; the report then states `context: same` as a limitation.

Pass identities and paths only: repository, checkout path, base ref, head or working-tree state, task source, implementation-plan path, instruction bundle path and fingerprint. Never pass the implementer's reasoning or claims of correctness.

## Workflow

Use **resolve → inventory → search → analyze → verdict → report**:

1. Resolve the exact change: base ref, head SHA, and uncommitted paths when the change is not committed. Read the complete diff.
2. Inventory each changed unit and its behavior delta with the guide's checklist, deletions and renames included.
3. Find every usage of each unit across the repository with `rg` and exact names (CodeGraph only when the user asks) plus the indirect forms the guide lists. Include declared cross-repository consumers when the repository context names them. Record each search.
4. Read each usage in context and classify it `safe`, `regression`, `needs-test`, or `unverified`, with `path:line` and the reason. Existing targeted tests may be run read-only to confirm a classification.
5. Decide the verdict: `FOUND` when any usage is a `regression`; `INCOMPLETE` when none is but an `unverified` usage could hide one; otherwise `NONE`.
6. Report with the output contract below.

## Outcome routing

The caller, never this skill, acts on the verdict:

- `NONE`: continue to the test-planning gate. Pass every `needs-test` usage to `test-planner` as a required regression case; when that gate does not apply, as for an Agent Context target, cover it in the change's targeted validation, else report it as a required action.
- `FOUND`: return the findings to the implementation owner that made the change for correction, then run this gate again at the new head. At most 3 passes per implementation or correction; a third `FOUND` stops with `NEEDS_HUMAN_DECISION`. Inside `task-delivery-controller`, these passes never consume a review correction cycle.
- `INCOMPLETE`: pass each `unverified` usage to `test-planner`, or to the targeted validation when that gate does not apply, as a required regression case and name it in the final report; when no test can reach it either, report it as a required action.

## Output contract

Return, in the user's language:

1. First line exactly `REGRESSION: NONE`, `REGRESSION: FOUND`, or `REGRESSION: INCOMPLETE`.
2. The analyzed identity: repository, base, head (12 characters) or working-tree state, and the execution context used.
3. The changed units with their behavior delta.
4. The usage table: unit, usage `path:line`, classification, reason.
5. Each regression with the breaking usage, the changed line, the observable failure, and the smallest correction direction, without code.
6. The `needs-test` and `unverified` usages as regression cases, for `test-planner` or, when the test gates do not apply, for the change's targeted validation.
7. The searches run and the coverage limits.

## Boundaries

- Read-only on the target: never edit, format, stage, commit, push, or create files in it.
- Never publish comments, reviews, labels, or Jira changes, and never issue a review verdict.
- Never plan the full test surface or run new tests; `test-planner` and `implementation-tester` own them.
- Never report a usage as checked without having read it, and never claim exhaustive coverage when a search could not run.
- Apply the privacy rule of section 12 of `docs/development-workflows.md` in the verified Agent Context root to the report.

## Skill maintenance

Durable changes to this skill: `.agents/skill-maintenance.md` (Agent Context) and `skill-updater`.

## Examples

- “Check this branch for regressions in every caller of the changed function.” Trace each usage, including indirect consumers and covering tests, and report the current-head regression verdict and any unverified usages; do not fix or issue a PR review.
- “Find regressions introduced by the latest SQL procedure change.” Trace callers, dependencies and tests, compare the old and new contracts, and route proven regressions to the implementation owner.
