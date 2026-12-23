# Bug Fixing Guide

Use this guide when the primary task is to diagnose and implement a software defect correction. This is an implementation workflow, not a code-review, CI-only, test-only, or publication workflow.

## Reading table

Read every module, in table order, before repository edits. The last column says when each one governs the work.

| Module | Covers | Read |
|---|---|---|
| `BUG_FIXING_FOUNDATIONS.md` | execution sequence, specialist handoffs, and failure recovery | always, first |
| `BUG_FIXING_SOURCE_HIERARCHY.md` | source priority and conflict handling | always, before edits |
| `BUG_FIXING_PREPARATION.md` | target, workspace, plan, access, and branch preparation | always, before edits |
| `BUG_FIXING_TARGET_AND_ROOT_CAUSE.md` | freshness, reproduction, and root-cause analysis | always, before edits |
| `BUG_FIXING_RISK_AND_IMPLEMENTATION.md` | risk passes and minimal implementation rules | always, before edits |
| `BUG_FIXING_TESTS_AND_COMMITS.md` | test delegation, validation, proof of the fix, and optional commit boundaries | always, before edits; apply again during validation |
| `BUG_FIXING_PROPOSALS_AND_OUTPUT.md` | proposal fallback when repository writes are unavailable or only instructions are requested, CI and review evidence, and completion output | always, before edits; apply again before reporting |
| `BUG_FIXING_COMPLETION.md` | final quality gate | always, before edits; apply again before reporting |

## Ownership

This skill owns root-cause diagnosis and application-code correction. It consumes, but does not reproduce, the current workflows owned by:

- `implementation-planner` for plan creation, persistence, and freshness;
- the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root for substantive test creation or repair;
- `review-follow-up` for review-feedback workflows;
- `gh-fix-ci` for CI-focused repair;
- `yeet` for publication.

Treat GitHub comments and review threads as read-only evidence in this skill.
