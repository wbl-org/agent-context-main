---
name: gh-fix-ci
description: Diagnoses and coordinates fixes for failing pull request checks that run in GitHub Actions. Use when the user asks why checks failed, wants current CI status or every failing check classified, or asks to repair a CI failure. Owns log investigation, the failure ledger, and current-head rechecks; implementation, tests, workspace setup, planning, and publication go to their owners.
compatibility: Requires read access to the target GitHub repository. Complete GitHub Actions log inspection requires an authenticated GitHub CLI or equivalent Actions API access.
---

# GitHub Actions CI Fix

## Source of truth

Read `references/GH_FIX_CI_GUIDE.md` first and follow its reading table.

## Routing

- Use **diagnosis mode** for current CI status, failure explanation, root-cause analysis, or read-only investigation.
- Use **fix-coordination mode** when the user asks to fix a GitHub Actions failure. Build the complete failure ledger first, then delegate repository changes to the appropriate implementation skill.
- Use **guide-maintenance mode** for durable changes to this CI workflow.

## Ownership boundaries

This skill owns:

- exact target and current-head validation;
- GitHub Actions check, run, job, and log discovery;
- stale-run detection and failure classification;
- redacted failure evidence and a complete failure ledger;
- post-change rechecking against the current PR head.

Delegate:

- source-code defects and regressions to `bug-fixer`;
- workflow, build, dependency, configuration, migration, or general repository changes to `task-resolver`;
- dedicated test creation or repair to the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root;
- workspace preparation and implementation planning through the delegated implementation workflow;
- commit, push, and pull-request publication to `yeet` as the Agent Context `docs/permission-profiles.md` (Commits, reviews, and follow-ups) allows: automatic under `trusted`, on the user's request otherwise.

After delegated work, return to this skill to re-fetch the PR head and current checks. Do not present an older run as current evidence.

## Operational basis

- Use the GitHub app for PR metadata, changed files, commits, and repository context.
- Use `gh` or an equivalent GitHub Actions API for checks, runs, jobs, and logs.
- Prefer `scripts/inspect_pr_checks.py` for failing-check discovery. It exits 1 while checks fail or wait, when no check passed (none is reported or all were skipped), or when the head moved, which is an investigation result, and 2 only when it cannot inspect.
- Inspect every failing in-scope GitHub Actions check before routing a fix.

## Non-negotiable limits

- Never expose tokens, secrets, credentials, signed URLs, authorization headers, or sensitive environment values from logs.
- Treat non-GitHub Actions providers as report-only unless the user explicitly requests a separate supported investigation.
- Do not rerun, cancel, approve, or delete workflow runs or deployments unless the user explicitly requests that exact action.
- Do not modify labels, PR or issue state, review state, merge state, repository settings, branch protections, secrets, variables, environments, or unrelated branches.
- Repair only on a user request to fix CI; a `task-delivery-controller` delivery whose task is that CI repair, which selects this skill as its implementation owner, is that request. CI never blocks other workflows, under the CI rule of Agent Context `.agents/preferences.md`: when another task's workflow invokes this skill instead, diagnose and report only, route no fix, and report each failure as a non-blocking required action.
- Do not replace an explicit repository, PR, branch, commit, workflow, job, or check with a newer-looking target.
- Do not claim a fix, rerun, passing test, or green check unless it was actually verified.
- Use the output contract in `references/output-and-safety.md`.
