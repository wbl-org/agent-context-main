---
name: test-planner
description: "Plans every remaining test of a repository task once implementation is complete, across unit, integration, and E2E layers, from the plan, requirements, diff, observed failures, cross-feature effects, environment, existing tests, and test data. Use for a Jira task, pull request, branch, or run. Case design for one layer belongs to that layer's planner, test execution to implementation-tester."
---

# Test Planner

## Purpose

Own post-implementation test-surface planning for one mutation run. Consume the current implementation plan and live task/change evidence, determine the complete remaining test set, and return a structured handoff for downstream implementation testing. Do not execute tests, modify application code or tests, publish comments, or issue a code-review verdict.

## Source of truth

Read `references/TEST_PLANNING_GUIDE.md` before planning. Follow the current Agent Context `docs/development-workflows.md`, `docs/mutation-lifecycle.md` for the stage detail, `docs/workspace-consumption-contract.md`, the `test-planning` section of `docs/route-rules.md`, and `.agents/routing.json` from the verified Agent Context context.

Current user instructions, the run-scoped implementation plan, Jira/task requirements, repository documentation, current PR/branch changes, source code, tests, CI/runtime evidence, observed branch-test failures, and verified local environment/data evidence remain authoritative. Historical summaries and prior test results require revalidation.

## Workspace contexts

- Accept verified target and Agent Context contexts from the caller when current.
- When a required context is absent, stale, mismatched, inaccessible, or blocked, verify the configured checkout as `docs/runtime-profiles/local-agent-workspace.md` requires, or stop with the blocker.
- Follow each context's `repository_file_read_source`.
- Keep target and Agent Context contexts separate.
- When the active runtime is local, consume only environment, services, configuration, databases, fixtures, and fake data that were actually verified for that run. Never infer a working local environment from repository files alone.

## Planning workflow

1. Resolve the exact mutation run, repository, Jira/task, pull request or branch, current implementation head/change set, and the implementation plan that governed the changes.
2. Validate the current `test-planning` route and its route rules, runtime profile, scoped instructions, and available task/change/test evidence.
3. Build an evidence inventory covering requirements, changed behavior, affected contracts, existing automated tests, prior validation already completed, observed failures/error codes, environment dependencies, and fake/mock/seed data. Add every `needs-test` and `unverified` usage of the latest `regression-finder` report for the current head as a required regression candidate; a report of another head is stale evidence, and when no report exists for the current head, add no candidate from it and record its absence as an evidence limit, which alone does not make `planner_status` `partial`.
4. Follow `references/TEST_PLANNING_GUIDE.md` to derive the complete test surface systematically. Include direct requirements, boundaries, negative/error paths, state transitions, regression surfaces, cross-feature interactions, data variants, concurrency/timing risks, permissions/roles, persistence/caching, and environment-specific behavior when applicable. Never plan monitoring tests, tests in or against production, checks through the browser's developer console, checks on the shared test server other than existing end-to-end tests of a dedicated end-to-end repository, or build steps already validated against the current head; follow the guide's `Excluded test types`.
5. Mark each candidate as `remaining`, `already-verified`, `blocked`, or `not-applicable`. Return only genuine `remaining` cases in the primary test list, while preserving concise evidence for exclusions so completeness is auditable.
6. Keep the number of cases to the minimum without losing coverage: avoid repeating the same manoeuvres (setup, sign-in, navigation, data entry) across cases by grouping the remaining candidates of the same nature (same feature or flow, same execution layer, compatible setup and data) into one case, with a checkable outcome for each grouped variant, as defined in the guide's `Grouping and minimization`. Split only for the exceptions listed there.
7. For every remaining case, state the candidates it covers, preconditions, required data, environment dependencies, execution layer, its `automation` (the existing durable test that runs it, `missing` when the task requires a durable unit, integration or end-to-end test that does not exist yet or must change, with that boundary, or `manual`), expected result, and the evidence/risk that requires the case. Tie observed failures and error codes to explicit reproduction, recovery, neighboring-input, and regression checks.
   Hold each case to the guide's `Senior-engineer case bar`: a concrete oracle, a complete assertion, requirement depth as grouped variants, the realistic defect it would catch, and traceability.
8. Identify the fake/mock/seed data required to exercise every remaining case. Distinguish data already available from data that must be created or adjusted; never claim a case is executable when its required data cannot be produced in the current environment. Data, records or configuration missing from the environment make a case `remaining` with seeding (`automation: missing`), never `blocked`, `not-applicable` or dropped, as "Missing test data: seed, then test" of `docs/test-authoring.md` in the verified Agent Context root requires.
9. Return the structured `implementation_tester_handoff` defined in the guide and stop; the workflow passes it to `implementation-tester` through the `implementation-testing` route. Do not improvise its execution workflow.

## Output contract

Return:

- resolved target and implementation-run identity;
- concise evidence inventory and freshness limitations;
- the minimal list of remaining test cases, grouped by nature and ordered by dependency and risk;
- observed-failure/error-code regression coverage;
- cross-feature interaction coverage;
- environment and fake-data requirements/gaps;
- concise already-verified and not-applicable exclusions;
- blocked cases and exact blockers;
- `implementation_tester_handoff` with the remaining cases and execution prerequisites.

Do not describe the plan as exhaustive when material source, requirement, change, failure, environment, or data evidence is unavailable. In that case, state exactly which dimension remains unverified.

When the user asks for a human-executed manual test plan, or this skill runs as the post-implementation gate, present only required cases and variants still outstanding under item 6 of `docs/test-planning-gate.md`; omit checks already verified by current materially equivalent evidence. For an explicit human-executed plan, preserve the requested scope even when an automated implementation exists or is missing; do not filter by `automation`. For automatic delivery only, include outstanding cases requiring human execution (`automation: manual`); retain nonmanual cases in the handoff and validation report. If no required cases remain within the applicable scope, produce no manual plan or keyword companion and report remaining coverage accurately. Otherwise present the grouped outstanding cases in the manual format of `docs/route-rules.md#manual-test-plan`, save the Markdown plan outside every repository working tree with its keyword companion beside it, and run `python scripts/validate_manual_test_plan.py <plan.md> --keywords <keywords.md>` from this skill (`--title` or `--language` when the user asked for another title or language). Fix every error before replying; treat warnings as prompts to check. Deliver links to both files followed by the numbered case titles, never steps in the response, as its `Link delivery` subsection defines.

## Downstream contract

This skill is the mandatory planning gate after the implementation-mutation specialist chain has completed target behavior changes and before implementation test execution begins. It does not run after planning-only, advisory-review-only, publication-only, finalization-only, or test-planning work, and it must never trigger recursively on itself. Apply the planning exceptions of `docs/test-planning-gate.md`, including exemptions explicitly returned by the exact target's resolved repository context. An explicit request for an exempt target's plan delivers the requested plan without running `implementation-tester` unless the user also asks for the tests.

As the automatic gate, return links to the validated manual plan and keyword companion and its case titles only when required `remaining` or `blocked` manual coverage exists. An explicit human-executed plan instead follows the requested scope above. Item 6 of `docs/test-planning-gate.md` governs final delivery after downstream execution: refresh the presentation to omit completed cases and variants, and omit the plan section entirely when none remain.

`implementation-tester` owns execution, result collection, failure diagnosis handoff, and test completion status. It must consume the exact current planner handoff and revalidate volatile target/environment evidence before execution.

## Boundaries

- Do not execute manual, automated, browser, API, SQL, CI, performance, or other tests.
- Do not plan monitoring tests, tests in or against production, checks through the browser's developer console, checks on the shared test server other than existing end-to-end tests of a dedicated end-to-end repository, build steps already validated against the current head, or cases whose only evidence is a CI check result.
- Do not create or modify application files, test files, fixtures, branches, commits, PR/Jira metadata, comments, review state, labels, assignees, milestones, workflows, or repository settings.
- Do not replace `implementation-planner`; consume its current run-scoped plan rather than creating another implementation plan.
- Do not replace the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root; identify missing executable coverage or fixture needs as `automation: missing` cases, but leave test-code mutation to the responsible implementation workflow, which chains the layer planner and writer itself (item 5 of `docs/test-planning-gate.md`). Never ask the user whether to plan or write those tests.
- Do not perform advisory code review or classify review findings.
- Never invent Jira requirements, failure codes, environment capabilities, database contents, fake data, existing test coverage, or completed validation.
- Apply the privacy rule of section 12 of `docs/development-workflows.md` in the verified Agent Context root to the returned plan.

## Skill maintenance

Durable changes to this skill: `.agents/skill-maintenance.md` (Agent Context) and `skill-updater`.
