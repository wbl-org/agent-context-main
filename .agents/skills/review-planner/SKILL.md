---
name: review-planner
description: "Create and persist a stable run-scoped review-plan before an advisory code review or re-review of a pull request, branch, commit, or requested range. Use when a fresh review verdict will be produced and the reviewer needs an explicit coverage plan without pre-judging findings."
---

# Review Planner

## Purpose

Own the stable review-plan lifecycle for one advisory review execution. Resolve the exact review target and intended coverage, create `plans/<run-id>/review-plan.md`, persist it before technical review passes begin, and return volatile review identities separately. Do not perform the review, classify findings, decide a verdict, or publish review comments.

## Source of truth

Resolve and synchronize plan/log persistence through the verified Agent Context `docs/evidence-store.md` when configured; its shared-repository routing supersedes co-located persistence assumptions in this skill and guide.

Read `references/REVIEW_PLAN_GUIDE.md` before planning. Follow the current Agent Context `docs/development-workflows.md`, sections 2 and 4 of `docs/review-workflows.md` for review plans and their persistence, `docs/workspace-consumption-contract.md`, the review routes section of `docs/route-rules.md`, `.agents/routing.json`, and `templates/development/review-plan.md` from the verified Agent Context context. Use the current `pr-reviewer` contract to identify required review coverage without copying its detailed rules into this skill.

Current user instructions, repository documentation, GitHub, Jira, source code, tests, prior review feedback, and runtime evidence remain authoritative. A review plan is stable coverage intent for one review execution, not a review result or a snapshot of volatile identities.

## Workspace contexts

- Accept verified target and Agent Context contexts from the caller when current.
- When a required context is absent, stale, mismatched, inaccessible, or blocked, verify the configured checkout as `docs/runtime-profiles/local-agent-workspace.md` requires, or stop with the blocker.
- Follow each context's `repository_file_read_source`.
- Keep target and Agent Context contexts separate.

## Planning workflow

1. Resolve the exact repository, pull request, branch, commit range, requested review type, and current live evidence without substituting another target.
2. Validate the target/reference contexts, selected `Review-Plan` planning project, runtime profile, scoped instruction fingerprint, and the current `fresh-review` route owned by `pr-reviewer`.
3. Assign a unique review run ID when the caller has not already assigned one.
4. Inspect only the requirements, changed-area inventory, repository rules, prior-feedback categories, tests, and cross-file contracts needed to define complete review coverage.
5. Create the stable plan at `plans/<run-id>/review-plan.md` from the current template. Describe what must be inspected and why; never predict findings, severity, or verdict.
6. Keep volatile head/base SHAs, Jira/source timestamps, comment/review/thread IDs, CI identities, artifact IDs, and temporary paths out of the plan. Return them as `review_planning_evidence`.
7. Persist the new run-scoped review plan before `pr-reviewer` begins technical review passes. Save the verified review plan under the evidence root that `dev_run.py new` or `evidence_store.py sync` returns, then publish it right away with `evidence_store.py publish` under the profile's Agent Context publication rule, named in section 6 of `docs/runtime-profiles/local-agent-workspace.md`.
8. Return both contexts, run ID, plan path/status, review planning evidence, verified persistence identity, assumptions, limitations, and blockers.

## Downstream contract

`pr-reviewer` in the downstream `Review` project consumes the exact run ID and verified review-plan path, then independently revalidates current evidence and owns every technical review pass, finding, severity classification, verdict, freshness check, and advisory publication action. The reviewer may expand coverage when current evidence requires it; the plan never limits or overrides ordinary inspection coverage, and its end-to-end journeys are the minimum evidence set.

Ordinary target-head, task, review-comment, CI, or instruction movement does not rewrite the stable review plan unless it materially changes the requested review objective, scope, required passes, acceptance coverage, evidence strategy, risks, dependencies, or blockers. A separate review execution gets a separate run ID and plan path, except a bounded re-review under `docs/review-workflows.md`, Advisory review plans: it reuses the latest plan and does not run this skill.

## Boundaries

- Do not perform code review findings analysis beyond what is necessary to define neutral inspection coverage.
- Do not classify prior feedback as resolved/unresolved/not applicable, assign severity, decide `Approved`/`Changes requested`, or publish any GitHub/Jira comment.
- Do not edit application files, tests, branch history, PR/Jira metadata, official review state, labels, assignees, milestones, or repository settings.
- Never create or modify `implementation-plan.md` for an advisory review. `review-plan.md` is a separate review-only artifact and does not authorize application mutation.
- Keep reviewer independence: do not encode suspected defects, expected verdicts, or implementation recommendations as facts in the plan.
- Apply the privacy rule of section 12 of `docs/development-workflows.md` in the verified Agent Context root to every review plan.
- If review-plan persistence is unavailable, return the complete proposed plan and exact limitation without claiming it was saved; `pr-reviewer` must not treat an unverified plan as persisted.

## Skill maintenance

Durable changes to this skill: `.agents/skill-maintenance.md` (Agent Context) and `skill-updater`.
