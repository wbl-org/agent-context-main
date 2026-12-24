---
name: bug-fixer
description: Diagnoses and implements minimal software bug fixes in an existing repository. Use when the user asks to fix a defect, regression, runtime error, failing behavior, broken branch, data issue, or reproducible software problem. Needs a verified workspace and current plan; plan-only requests, workspace setup, review follow-up, CI repair, test authoring, and publication belong to their owners.
compatibility: Requires access to the target repository and the tools needed by that repository's documented validation workflow.
---

# Bug Fixer

## Purpose

Own root-cause diagnosis and the smallest complete implementation that corrects a verified software defect. Work from a verified repository snapshot, preserve repository conventions, validate the changed behavior, and report evidence honestly.

Do not own workspace preparation, implementation-plan persistence, review-thread handling, CI-only repair, test-only work, or publication.

## Source of truth

Read `references/BUG_FIXING_GUIDE.md` and the modules in its reading table before editing. Apply the user's current request and the current repository instructions before this skill's general workflow. Treat current code, tests, issue requirements, CI, and runtime evidence as live facts; treat prior plans, reports, and memories as revalidatable context only: a plan guides the implementation but never overrides newer user instructions, repository documentation, or that evidence. Research an external technical fact publicly only when it could materially change the diagnosis or the implementation, with private context generalized.

## Routing

Route immediately when another skill owns the primary task:

- create or refresh the implementation plan: `implementation-planner`;
- verify or implement review feedback: `review-follow-up`;
- debug or repair GitHub Actions failures: `gh-fix-ci`;
- create, repair, or review automated tests as the main task: the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root;
- publish commits, push branches, or open a draft pull request: `yeet`;
- use a more specific domain skill when the changed area matches one.

Continue here when the main objective is diagnosing and correcting the software defect itself.

## Required workflow

Use **resolve -> prepare -> diagnose -> implement -> validate -> report**:

1. Resolve the exact repository, target, defect, expected behavior, and available evidence without substituting a different target, such as a newer-looking branch, PR, or issue. Verify the available filesystem, repository, connector, runtime, test, and write capabilities before promising an action. When evidence is missing but a safe partial diagnosis is possible, continue and label the limitation.
2. Obtain a verified workspace from the caller, accepted only with its repository identity, target revision, clean-state, and unfinished-operation evidence, or verify the configured checkout as `docs/runtime-profiles/local-agent-workspace.md` requires. Use connectors for live remote metadata and issue context.
3. Obtain and revalidate the current implementation plan through `implementation-planner` and the active `agent-context` protocol before source edits.
4. Read applicable repository instructions and inspect the current code path, tests, configuration, history, issue context, CI, and runtime evidence needed to explain the failure.
5. Identify the most likely root cause and distinguish verified facts, deductions, assumptions, and unreproduced behavior.
6. Implement the smallest complete correction. Avoid unrelated refactors, formatting churn, dependency upgrades, and metadata changes.
7. Keep proof of the fix (`references/BUG_FIXING_TESTS_AND_COMMITS.md`, "Proof of the fix"): for a logic defect, a regression test at the lowest layer that reproduces it, observed failing on the unfixed code and passing after, created or repaired by the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root; for a visual defect, a before and an after capture of the same view; otherwise an exemption recorded with its reason. Run the targeted repository-native validation that applies to the completed fix.
8. Run the mandatory `regression-finder` gate on the final change, as that skill's execution context requires, unless the caller runs it as its own stage, as `task-delivery-controller` does. Correct each regression it finds and run it again, within its pass bound, before reporting the fix validated.
9. Reinspect the final diff and revalidate the target snapshot before reporting completion. When the post-implementation `test-planner` gate ran (`docs/test-planning-gate.md`), the final report delivers its manual test plan as item 6 there defines.

10. Before a standalone mutation's final report, execute the applicable end-of-task checklist in `docs/mutation-finalization.md` ("Owner closeout before the final report"). Delegate authorized publication to `yeet` and applicable review follow-up to its owner; enter stage 8 through the top-level lifecycle. When called by a delivery controller or another mutation owner, return the validated handoff instead and let that owner complete the checklist.

## Boundaries

- Do not clone, switch, reset, clean, stash, or create worktrees in this skill.
- Do not define storage paths, plan schemas, invalidation rules, or concurrency protocols; follow the current `agent-context` documentation through `implementation-planner`.
- Do not create, edit, reply to, resolve, or delete GitHub comments, reviews, or review threads.
- Do not change unrelated branches, labels, PR state, issue state, repository settings, or unrelated metadata.
- Do not rebase, reset, amend, squash, force-push, move a branch backward, or rewrite existing history. If unresolved conflicts make the requested change unsafe, report the exact blocker instead.
- Delegate normal commits and publication to `yeet`. Only create a local checkpoint commit when explicitly delegated by the delivery controller under the authorized level, as `docs/permission-profiles.md` (Commits, reviews, and follow-ups) defines; follow `yeet`'s commit-message contract and repository rules.
- Under a local-agent profile, before committing to an open pull request's branch, take or check its `pr` and `branch` session leases (Agent Context `docs/runtime-profiles/local-agent-leases.md`, `python <Agent Context checkout>/scripts/session_lease.py`) and stop when another live session holds one.
- Before asking for any review of the fix, and before each re-review, apply the Agent Context author pre-review gate (`docs/author-pre-review-gate.md`).
- Never claim a reproduction, test, write, commit, or fix succeeded without direct evidence.

## Modes

### Implementation mode

Diagnose and implement the requested defect correction using the required workflow.

### Proposal mode

When repository writes are unavailable or the user asks for instructions only, provide precise file-by-file changes, affected symbols, and validation steps without claiming that code was changed.

### Failure recovery

When this skill's own durable instructions cause an avoidable failure, invoke `skill-updater`, repair the smallest reusable cause, verify the repaired skill, and resume from the last safe checkpoint when authorized.

## Skill maintenance

Durable changes to this skill: `.agents/skill-maintenance.md` (Agent Context) and `skill-updater`.
