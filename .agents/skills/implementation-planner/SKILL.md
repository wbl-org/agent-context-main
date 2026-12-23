---
name: implementation-planner
description: Creates and persists stable run-scoped implementation plans before repository or skill source edits, for Jira tasks, issues, pull requests, branches, fixes, CI repairs, tests, refactors, or migrations. Use when a plan is requested on its own, including a plan-only request for a fix, CI repair, or review feedback. Needs verified repository context; persists plans in the configured evidence repository.
compatibility: Requires verified repository contexts plus a verified local wbl-org/agent-context checkout (local-agent profiles).
---

# Implementation Planner

## Purpose

Own the stable implementation-plan lifecycle for one mutation execution. Assign or consume the run ID, resolve the exact target, inspect current evidence through verified contexts, create `plans/<run-id>/implementation-plan.md`, persist it before source edits, and return the plan plus volatile execution evidence separately. Do not prepare workspaces or implement application changes.

## Source of truth

Resolve and synchronize plan/log persistence through the verified Agent Context `docs/evidence-store.md` when configured; its shared-repository routing supersedes co-located persistence assumptions in this skill and guide.

Read `references/IMPLEMENTATION_PLAN_GUIDE.md` before planning. Follow the current Agent Context `docs/development-workflows.md`, section 3 of `docs/development-mutation-protocol.md` and stage 6 of `docs/mutation-lifecycle.md` for implementation plans, `docs/workspace-consumption-contract.md`, `.agents/instruction-index.json`, the repository scope selected for the exact source repository, and `templates/development/implementation-plan.md` from the verified local reference context. Treat the scoped instruction fingerprint supplied by stages 2-5 as current evidence; do not rebuild a complete documentation inventory in the plan.

Current user instructions, repository documentation, GitHub, Jira, source code, tests, CI, and runtime evidence remain authoritative. A plan is stable intent for one run, not a snapshot of every volatile source identity.

## Workspace contexts

- Accept verified target and Agent Context reference contexts from the caller when current.
- When a required context is absent, stale, mismatched, inaccessible, or blocked, verify the configured checkout as `docs/runtime-profiles/local-agent-workspace.md` requires, or stop with the blocker.
- Follow each context's `repository_file_read_source`.
- Keep target and reference contexts separate.

## Planning workflow

1. Resolve the exact repository/PR/branch/Jira/issue target and current live evidence without substituting another target.
2. Validate the target/reference contexts and mutation-lifecycle stage 1-5 evidence, including runtime profile and scoped instruction fingerprint.
3. Assign a unique run ID before plan persistence when the caller has not already assigned one.
4. Inspect only the source, tests, configuration, feedback, CI, or runtime evidence needed to identify the smallest complete implementation scope.
5. For every planned change, record the exact repository-relative file. For each existing file, locate the current planning-time line range or ranges and a stable symbol/section/anchor; for a file that does not exist yet, record its exact intended path as `new file — no current lines` and never invent line numbers.
6. Enumerate the concrete cases the implementation must cover. For each materially applicable case, record the scenario/precondition, expected behavior, implementation location, planned validation, and coverage rationale; include boundary/error/compatibility/migration/concurrency/security/rollout cases only when they actually apply.
7. Classify the work as `new implementation` or `existing-behavior change`. A new implementation introduces a new feature, behavior, API, workflow, component, schema, data model, integration, or other materially new contract. For either classification, after researching available evidence, run the task-start understanding round of Agent Context `.agents/preferences.md` before implementation or source edits: one batch of 1-4 questions with 2-4 concrete options each (recommended first) on the goal, scope, success criteria, constraints, and open material choices, then, under `ask`, a restated understanding confirmed by an explicit yes. Never repeat already-known facts; if authoritative evidence resolves everything, the restatement is the only question under `ask`. Record the questions, answers, confirmation, and resulting decisions, and keep the plan `blocked` or `partial` until the checkpoint is answered. Under `trusted`, follow the defaults, session-wide round limit, independent-task handoff and same-task resumption rules in `references/IMPLEMENTATION_PLAN_GUIDE.md`: the answers are the approval, ask nothing when all choices are settled, record each decision's actual evidence/default/user-answer provenance, and keep a genuinely unresolved checkpoint pending without dependent source edits.
8. Select the target directory using the canonical protocol and create the stable plan at `plans/<run-id>/implementation-plan.md` from the current template, or as the compact receipt when section 3 of `docs/development-mutation-protocol.md` allows it; steps 5 and 6 then shrink to its exact files and validation.
9. Keep volatile head/base SHAs, Jira/source timestamps, artifact IDs, instruction inventories, review/CI identities, and temporary workspace paths out of the plan. Return them as `planning_evidence` for the final immutable run record.
10. Persist the new run-scoped plan before source edits. Save the verified plan under the evidence root that `dev_run.py new` or `evidence_store.py sync` returns, then publish it right away with `evidence_store.py publish` under the profile's Agent Context publication rule, named in section 6 of `docs/runtime-profiles/local-agent-workspace.md`.
11. Return both contexts, run ID, plan path/status, planning evidence, verified persistence identity, and blockers.

## Downstream contract

Downstream mutation skills consume the exact run ID and plan path. Revalidate every recorded file, planning-time line range, and anchor against current source before editing. If the recorded range no longer identifies the intended code, refresh the affected-area evidence in the same run-scoped plan before source edits. Ordinary head/Jira/instruction/review/CI movement does not otherwise rewrite the stable plan unless it materially changes objective, scope, affected-file/line evidence, design decisions, sequence, acceptance coverage, validation strategy, risks, dependencies, or blockers.

Do not start implementation while the plan's mandatory task-start understanding checkpoint is pending, whatever its classification. A later execution gets a new run ID and plan path rather than taking ownership of another run's plan.

## Boundaries

- Do not prepare or repair repository contexts; report a broken one as a blocker.
- Do not edit application files, install dependencies, run project builds/tests, create application commits, publish branches, or mutate PR/Jira metadata.
- Do not hand-edit `state.json` or create routine standalone `validation.json`; immutable run evidence and the state projector own those concerns after implementation.
- Store plans only in private Agent Context, never in application repositories.
- Apply the privacy rule of section 12 of `docs/development-workflows.md` in the verified Agent Context root to every plan.
- If persistence is unavailable, return the complete proposed run-scoped plan and exact limitation without claiming it was saved.

## Skill maintenance

Durable changes to this skill: `.agents/skill-maintenance.md` (Agent Context) and `skill-updater`.
