---
name: task-resolver
description: "Implements scoped repository tasks in a verified workspace. Use when asked to implement a feature, migration, refactor or other non-defect source change from a Jira ticket, GitHub issue, branch, specification or explicit request, including merging the base branch into a pull request branch and resolving conflicts. A bug or regression goes to bug-fixer even when tracked as a ticket; review feedback goes to review-follow-up, GitHub Actions failures to gh-fix-ci, dedicated test work to the unit or E2E test specialty, and publication to yeet."
compatibility: Requires access to the target repository and any task sources needed to verify the requested implementation.
---

# Task Resolver

## Purpose

Own implementation of general repository tasks after the exact target, workspace, and implementation plan are verified. Make the smallest complete source change, coordinate delegated test work when needed, validate the result, and report evidence. Do not duplicate specialist workflows.

## Source of truth

Read `references/TASK_RESOLUTION_GUIDE.md` before implementation. Apply the current global instruction hierarchy and the repository's current documentation. Treat Jira, GitHub, source code, tests, CI, and runtime evidence as snapshot-specific facts that must be revalidated when they change.

## Routing

Route immediately when a narrower workflow owns the request:

- reproducible defect, regression, runtime error, broken behavior, or data bug: `bug-fixer`;
- checking whether prior review feedback, unresolved PR comments, or requested changes were addressed, or fixing them, without a new verdict: `review-follow-up`;
- GitHub Actions failures or CI-log diagnosis: `gh-fix-ci`;
- creation, repair, or review of automated tests as the primary task: the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root;
- commit, push, or pull-request publication: `yeet`;
- advisory PR or branch review without implementation, re-review of later commits, or any new advisory verdict: `pr-reviewer`.

Keep this skill for feature work, requested behavior changes, refactors, migrations, configuration changes, documentation-backed implementation, or Jira tasks that do not belong to a narrower specialist.

## Required contracts

- Accept a verified workspace from the caller. When none is available, verify the configured checkout as `docs/runtime-profiles/local-agent-workspace.md` requires and record its target identity, capabilities, and repository-file source.
- Require a current persisted implementation plan. Invoke `implementation-planner` when the plan is missing, stale, contradictory, blocked for required work, or incomplete.
- Do not reproduce workspace reuse rules, plan schemas, `agent-context` storage paths, invalidation matrices, test matrices, commit conventions, or publication procedures in this skill.

## Workflow

Use **resolve -> prepare -> read -> implement -> validate -> report**:

1. Resolve the exact repository, task, branch or PR, acceptance criteria, and requested behavior without replacing an explicit target.
2. Obtain the verified workspace and current implementation plan through the required contracts.
3. Read applicable repository instructions, task sources, current code, nearby tests, contracts, configuration, and supported history through the verified context's declared repository-file source.
4. Implement the smallest complete change for the planned scope. Delegate specialized defects, review feedback, CI repair, and substantial test work instead of recreating those workflows.
5. Run targeted validation allowed by the repository and environment. Inspect every changed section and the final diff.
6. Run the mandatory `regression-finder` gate on the final change, as that skill's execution context requires, unless the caller runs it as its own stage, as `task-delivery-controller` does. Correct each regression it finds and run it again, within its pass bound, before reporting the change validated.
7. Revalidate the target snapshot when live sources may have advanced, then report changed files, validation evidence, blockers, and delegated next steps. When the post-implementation `test-planner` gate ran (`docs/test-planning-gate.md`), the final report delivers its manual test plan as item 6 there defines.
8. Before asking for any review of the change, and before each re-review, apply the Agent Context author pre-review gate (`docs/author-pre-review-gate.md`).

9. Before a standalone mutation's final report, execute the applicable end-of-task checklist in `docs/mutation-finalization.md` (Mandatory mutation final maintenance handoff). Delegate authorized publication to `yeet` and applicable review follow-up to its owner; enter stage 8 through the top-level lifecycle. When called by a delivery controller or another mutation owner, return the validated handoff instead and let that owner complete the checklist.

## Boundaries

- Do not prepare or repair workspaces, author plan formats, maintain run-state protocols, debug GitHub Actions logs, conduct advisory reviews, resolve review threads, or publish commits in this skill. Delegate normal commits to `yeet`; only an explicitly delegated delivery-controller local checkpoint commit is allowed, following `docs/permission-profiles.md` (Commits, reviews, and follow-ups) and `yeet`'s commit-message contract.
- Do not create, edit, reply to, resolve, or delete GitHub comments, reviews, or review threads.
- Do not modify labels, assignees, milestones, projects, PR state, issue state, merge state, repository settings, protected branches, or unrelated branches.
- Do not rebase, reset, amend, squash, force-push, or rewrite existing history.
- Do not add planning or logging-only files to the application repository.
- Do not claim a file changed or a check passed without direct evidence.
- When writes are blocked, give exact file and symbol instructions, with replacement snippets when useful, never a raw unified diff.

## Skill maintenance

Durable changes to this skill: `.agents/skill-maintenance.md` (Agent Context) and `skill-updater`.
