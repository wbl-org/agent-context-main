# Review Plan Guide

## Contents

- Execution order
- Context and instruction evidence
- Run identity and storage
- Stable review-plan contents
- Neutrality and reviewer independence
- Coverage design
- Revalidation and plan changes
- Persistence
- Output

## Execution order

Use **resolve -> read -> plan -> persist -> verify -> hand off**.

1. Resolve the exact review target and requested review mode.
2. Consume verified target/reference contexts and current `Review Plan` project instruction evidence.
3. Assign or reuse the current review run ID.
4. Inspect only evidence needed to define complete, neutral review coverage.
5. Create the stable run-scoped review plan from the repository template.
6. Persist and verify that unique path before technical review passes begin.
7. Hand the plan and volatile review-planning evidence to `pr-reviewer`.

## Context and instruction evidence

Workspace preparation is an input, not a responsibility of this skill. Follow `docs/workspace-consumption-contract.md` and each context's declared repository-file read source. For Agent Context, require the current scoped instruction fingerprint, selected `Review-Plan` planning project, and runtime profile before plan persistence.

Read the current `pr-reviewer` contract only to identify the classes of coverage the reviewer must perform. Do not import its findings, severity, verdict, or publication decisions into the plan. Read repository-specific test, localization, formatting, architecture, security, and version rules from the reviewed target rather than hardcoding them here.

Use live GitHub/Jira/CI/review/runtime identities to plan correctly, but keep those volatile identities in `review_planning_evidence` rather than the plan body.

## Run identity and storage

Every fresh advisory review, and every re-review outside the bounded case of `docs/review-workflows.md`, Advisory review plans, owns one unique review run ID. Preserve a caller-provided run ID when it is current and unambiguous; otherwise create a deterministic unique execution identifier consistent with the Agent Context naming protocol.

Store the plan at:

```text
<target-directory>/plans/<run-id>/review-plan.md
```

Never create or replace a target-level `review-plan.md` for a new review. Never reuse another review execution's plan path because the PR or branch is the same. Never use `implementation-plan.md` for review planning.

## Stable review-plan contents

Start from `templates/development/review-plan.md`. The plan contains only review intent that should remain useful while current evidence is revalidated:

- run ID, repository, stable target descriptor, creation time, and plan status;
- review objective and review type (`review` or `re-review`);
- stable verified context and acceptance requirements;
- assumptions and open questions;
- in-scope and explicitly out-of-scope areas;
- changed-area or contract inventory at the level needed to organize coverage;
- an explicit end-to-end evidence set with one representative journey per materially changed application behavior, or the basis for an infrastructure-only exemption;
- planned review passes and evidence sources;
- acceptance-criteria coverage and test/validation evidence to inspect;
- review risks and safeguards, dependencies/blockers, and completion conditions.

Do not persist these volatile values in the plan:

- current, prior, base, or merge-base SHAs and exact comparison identities;
- Jira/source update timestamps;
- GitHub comment, review, thread, reaction, or check IDs;
- CI/workflow run identities;
- artifact IDs/digests or local materialization paths;
- executed review findings, severity, verdict, publication URL, or final validation result.

Return materially used volatile values as `review_planning_evidence` so the reviewer can revalidate them immediately before and during review.

## Neutrality and reviewer independence

A review plan exists to prevent omissions, not to precompute the answer.

- Describe inspection questions, contracts, passes, and evidence requirements neutrally.
- When prior feedback exists, plan to re-evaluate the relevant behavior against the current head; do not copy its prior classification as the expected current result.
- When planning evidence suggests a possible defect, convert it to an inspection objective (for example, “verify duplicate requests cannot race”) rather than a finding or expected failure.
- Do not set a target severity, verdict, or quota of findings.
- Do not prescribe an implementation fix unless the task requirement itself defines a required contract that must be checked.
- `pr-reviewer` remains free and required to expand ordinary inspection coverage when current evidence exposes additional in-scope contracts or required passes. The required E2E set is bounded by the named behaviors: do not add journeys per changed path. A bounded re-review does not run this skill and does not rewrite the plan: `pr-reviewer` preserves prior journeys and records, in its coverage report, one added journey for each distinct application behavior that later commits within the existing objective introduce. Start a fresh plan when the objective or scope changes, and when a plan has no explicit E2E set.

## Coverage design

Plan enough coverage to let the reviewer prove that every material changed area is inspected. Depending on the target, include neutral passes for:

- task/acceptance fit;
- per-file correctness;
- cross-layer contracts and persistence;
- regression analysis of intended changes, preserved behavior, affected consumers, and applicable interaction scenarios, using the regression coverage prompts of the review-plan template and the detailed pass in `pr-reviewer`'s `references/REVIEW_PASSES.md`, with the change's `regression-finder` report, when one exists, as input to re-verify;
- asynchronous/state/lifecycle/failure paths;
- security/privacy and input trust boundaries;
- data/cardinality/date/high-volume behavior;
- user-visible behavior and accessibility/localization when relevant; when the target has frontend localization, list the pages the change adds, modifies or affects so the translation pass checks each of them in full;
- repository-required and risk-driven tests;
- an explicit E2E evidence table: one representative journey and its expected observable result for each materially changed application behavior, with the evidence source to inspect; group paths that participate in the same behavior, and add no journey solely for another path;
- an explicit infrastructure-only exemption and its basis when no changed behavior reaches the running application;
- prior-feedback/current-head re-evaluation for re-reviews;
- final freshness revalidation.

Do not duplicate detailed pass definitions from `pr-reviewer`; name only the passes and target-specific evidence required for the current review.

### Senior-engineer acceptance bar

Write the acceptance coverage and completion conditions so that a completed review would satisfy an experienced reviewer, while staying neutral.

1. **Evidence per requirement, in two kinds.** Each requirement names the source evidence to inspect (code path, contract, query, configuration) and the test evidence to inspect. When the change has no runtime effect or falls under the infrastructure-only exemption above, name instead the basis of that exemption. A green CI check alone is never the test evidence.
2. **Test strength is inspected, not just test presence.** For each test the review relies on, plan to check that it asserts the expected result, exercises the boundary or failure condition, and would fail if the behavior regressed. A test that cannot fail does not count as coverage.
3. **Every consumer and failure path.** Plan the inspection of each caller, importer, override, API, SQL, configuration and event consumer of a changed contract, and of each error, rollback, retry, concurrency and stale-data path the change can reach. Phrase each as a neutral question (`inspect whether ...`), never as an expected finding.
4. **Boundary and trust pass.** Plan input boundaries, permission and identity boundaries, data volume and cardinality, migration and backward compatibility, and user-visible behavior when they materially apply, or record the evidence-based reason they do not.
5. **Intent versus scope.** Plan the check that each change serves a requirement and that no requirement is left without a change, and the check that unrelated behavior stayed untouched.
6. **No silent gaps.** Every material changed area and every applicable pass ends inspected or with an explicit residual limitation naming the missing evidence. Never close a requirement as covered on a statement of the author alone.
7. **Measurable completion conditions.** Each condition is a checkable statement about inspected areas, requirements covered by evidence of both kinds or by a stated exemption basis, limitations carried into the verdict gate, and the freshness revalidation done immediately before the verdict.

## Revalidation and plan changes

The persisted plan guides only its review execution. `pr-reviewer` must revalidate the current head, task context, prior feedback inventory, and repository instructions rather than trusting plan-time identities.

Do not rewrite the plan for ordinary head, Jira timestamp, comment, review, CI, or artifact changes when the review objective and coverage remain valid. Rewrite the same run-scoped plan only when evidence materially changes the review objective, scope, required passes, acceptance coverage, evidence strategy, risks, dependencies, blockers, or completion conditions. Preserve optimistic-concurrency protection on that path.

A separate review or re-review execution creates a separate run ID and review plan, unless it is a bounded re-review, which reuses the latest plan and its run ID.

## Persistence

The designated review-plan write remains part of the read-only review lifecycle. It authorizes only the unique run-scoped `review-plan.md`; it never authorizes application-source mutation, an implementation plan, `state.json`, immutable run records, routine validation state, or transfer of review ownership from `pr-reviewer`.

### Local-agent persistence

Under a local-agent profile, save the review plan under the evidence root that `dev_run.py new` or `evidence_store.py sync` returns before technical review passes, then publish it right away with `evidence_store.py publish` under the profile's Agent Context publication rule, named in section 6 of `docs/runtime-profiles/local-agent-workspace.md`, whatever repository the reviewed work targets. Return the plan's persistence state as `local-uncommitted` and its remote publication as `complete`, or as `pending` with the exact cause when the publication is blocked. Preserve unrelated dirty paths and do not use GitHub repository-file mutations from this skill.

## Output

Return the resolved target, contexts, run ID, run-scoped review-plan path, status (`ready`, `partial`, or `blocked`), verified plan persistence identity, concise `review_planning_evidence`, assumptions, unavailable evidence, and blockers. Do not claim that code review, verdict, advisory publication, implementation, tests, or final validation occurred.
