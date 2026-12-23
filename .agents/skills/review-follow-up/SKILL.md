---
name: review-follow-up
description: "Follows up on existing GitHub review feedback. Use when asked to collect or classify unresolved threads, check whether specific review comments were addressed, fix all or selected comments through implementation owners, or turn feedback into a Codex prompt. Owns existing-thread triage and correction; a new review or a fresh advisory verdict on later commits belongs to pr-reviewer."
compatibility: Requires read access to the target GitHub repository. Complete review-thread state requires GitHub GraphQL access or an authenticated GitHub CLI. Fixes require the delegated implementation skill's repository access; removing the verdict labels requires pull-request label permission.
---

# Review Follow-Up

## Source of truth

Read `references/REVIEW_FOLLOW_UP_GUIDE.md` first and follow its reading table.

## Modes

- **Fix follow-up** is the default when the user provides a PR, branch, issue, or generic follow-up request without explicitly asking for read-only analysis. Collect all applicable unresolved blocking and non-blocking feedback as one batch, then delegate the implementation.
- **Triage-only** verifies what is resolved, still open, partial, duplicate, invalid, or blocked without changing repository files.
- **Codex-prompt handoff** gathers verified context and writes the prompt instead of changing files.
- **Guide maintenance** updates durable follow-up behavior through `skill-updater`.

When the user selects threads or comments, the batch is that selection: record every other unresolved item in the ledger as `open`, noted as excluded by user scope, instead of fixing it.

In fix follow-up, an `Approved`, `No blocking items`, `Ready to merge`, or equivalent reviewer verdict never ends the workflow by itself. Keep every actionable non-blocking finding in the ledger and route it for implementation unless a verified exclusion or blocker applies.

## Ownership and delegation

This skill owns:

- exact target resolution for the follow-up;
- complete thread-aware review-context collection;
- feedback deduplication and classification;
- comparison of prior requests with later commits;
- routing the complete unresolved batch.

Delegate specialized work instead of reproducing it:

- fresh advisory review, re-review of later commits, or any new advisory verdict: `pr-reviewer`;
- software defects or regressions: `bug-fixer`;
- non-defect implementation, refactor, migration, configuration, or documentation work: `task-resolver`;
- GitHub Actions failures: `gh-fix-ci`, only when the user asks to repair CI (otherwise report them as non-blocking);
- dedicated test creation or repair: the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root;
- workspace verification: the implementation skill;
- implementation planning: `implementation-planner` through the implementation skill;
- commit, push, or pull-request publication: `yeet`;
- Codex handoff: this skill writes the prompt under Agent Context `docs/delegation-context.md`.

Keep one feedback ledger across delegated work. Do not mark the follow-up complete while an applicable blocking or non-blocking item remains unresolved, unless it has a verified exclusion or blocker.

## Mutation boundaries

- Treat GitHub comments, review threads, and existing review summaries as read-only evidence. Never create, edit, reply to, resolve, or delete them from this skill.
- Do not modify labels, review state, PR state, issue state, merge state, assignees, milestones, repository settings, protected branches, or unrelated branches. The one exception is fix follow-up step 7 of `references/workflow-and-modes.md`: once a commit that edits files of the PR is pushed to its branch, remove the `request-changes` and `approved` labels from that PR.
- Do not edit repository files directly from this skill. Route authorized fixes to the appropriate implementation skill.
- Preserve a user-specified PR, branch, issue, file, line, screenshot, acceptance criterion, or review thread.
- Do not claim complete feedback coverage when thread pagination, replies, resolved state, outdated state, or anchors could not be verified.

## Failure recovery

If this skill or a delegated skill fails unexpectedly, identify the responsible skill and use `skill-updater` for the smallest durable correction. Resume from the last verified checkpoint when safe. Do not classify denied permission, unavailable systems, safety restrictions, or platform limits as skill defects unless they were handled incorrectly.

## Skill maintenance

Durable changes to this skill: `.agents/skill-maintenance.md` (Agent Context) and `skill-updater`.
