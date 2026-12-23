---
name: implementation-tester
description: "Executes post-implementation validation from a current test-planner handoff: runs every remaining required test, assigns cases by capability, collects per-case evidence, revalidates the tested change, classifies the result, verifies cleanup, and routes defects or test gaps. Use to run or validate the remaining tests of a completed implementation; publication alone belongs to test-evidence-publisher. Runs that also need the Jira evidence comment hand it to that skill."
---

# Implementation Tester

## Purpose

Own post-implementation test execution and the implementation-test verdict for one mutation run. Consume the exact current `implementation_tester_handoff` from `test-planner`, execute or coordinate every required remaining case with the right verified executor, preserve auditable evidence, and return completion status without modifying production or test source.

## Source of truth

Read `references/IMPLEMENTATION_TESTING_GUIDE.md` before execution. Follow the current Agent Context `docs/development-workflows.md`, `docs/mutation-lifecycle.md` for the stage detail, `docs/test-planning-gate.md`, `docs/implementation-testing-gate.md`, `docs/workspace-consumption-contract.md`, the test execution routes section of `docs/route-rules.md`, and `.agents/routing.json` from the verified Agent Context context.

Treat the current user request, exact planner handoff, run-scoped implementation plan, current task/Jira requirements when applicable, current target change identity, repository documentation, actual runtime/environment evidence, and observed test outputs as authoritative. Historical test results or earlier heads are evidence only after freshness is revalidated.

## Required input

Require the current `implementation_tester_handoff` produced by `test-planner`. Preserve:

- `run_id`;
- `target`;
- `current_change_identity`;
- `planner_status`;
- ordered `remaining_test_ids` and complete `cases`, including the `covers` list of a grouped case;
- environment and data prerequisites;
- known failures/error-code mappings;
- interaction groups;
- already-verified summary;
- blocked cases;
- freshness requirements.

Do not silently delete, rename, weaken, merge, or reinterpret planner case IDs. A test execution may use multiple commands or steps for one case, but the parent planner case remains the unit of coverage and verdict accounting.

## Workspace and capability contexts

- Accept current verified target and Agent Context contexts from the caller.
- When a required context is absent, stale, mismatched, inaccessible, or blocked, verify the configured checkout as `docs/runtime-profiles/local-agent-workspace.md` requires, or stop with the blocker.
- Follow each context's declared repository-file read source.
- Under a local-agent profile (`chatgpt-local`, `codex-local`, `claude-local`, `copilot-local`) or the `claude-app` cloud clone, use only the repository, services, databases, configuration, fixtures, and commands actually verified for that execution.
- If the active platform cannot delegate a required local case, mark that case blocked. Never fabricate a local-agent run.

## Executor split

Assign each case by capability, not by preference.

Case accounting, evidence sufficiency, failure classification, and the final verdict belong to the local agent running this skill.

Read [handoff-and-executors.md](references/handoff-and-executors.md) for metadata, local-agent, dedicated end-to-end and external/manual executor rules. Apply them before assigning cases; the dedicated end-to-end repository uses the two-run procedure in section 15 of the guide.

## Execution workflow

1. Resolve the exact mutation run, target, planner handoff, current implementation plan, runtime profile, and `implementation-testing` route.
2. Revalidate every planner freshness requirement before executing tests. If the implementation changed materially from `current_change_identity`, stop with a re-plan requirement; do not continue against stale coverage.
3. Build an executor assignment and prerequisite map for every remaining and blocked planner case. Preserve required interaction-group ordering and dependencies.
4. Verify setup, environment, permissions, fake/mock/seed data, reset strategy, and cleanup strategy before each execution group. Do not mutate durable source merely to make a case executable: create temporary data as the guide's section 5 allows, or route the durable seeding a case lacks to the applicable test writer, never blocking the case for missing data ("Missing test data: seed, then test" of `docs/test-authoring.md`). Under a local-agent profile, first run `python <Agent Context checkout>/scripts/env_preflight.py --repository <repository folder> --workspace <checkout> --repair` with the needs of the group's layers (`--needs docker,sqlserver,playwright` as they apply); on a `blocked` need, tell the user its `repair`, rerun the preflight with a bounded `--wait-seconds` (in the background where the client re-invokes the agent when a command ends) and resume when it passes instead of ending the turn; block only the cases that need a need still `blocked`, and copy the report's `blockedNeeds` into the run record's `blockedNeeds`. Start, rebuild or use a Docker stack only as "Test stacks: protect other workspaces'" of `docs/test-authoring.md` says.
5. Execute independent safe cases even when another case is blocked. Serialize cases when they share mutable state, environment, database rows, files, services, or order-sensitive interactions.
6. Record one evidence-ledger entry per planner case following the guide. A green command is not sufficient unless its assertions materially prove the planner case's expected result. For a grouped case, record a result for every variant it covers, continue after a failed variant when the state allows, mark the rest `not-reached` with the cause, and derive the case outcome and status from those results as the guide's section 7 defines.
7. When a case fails, classify the failure before routing. Preserve the exact observed error code/message when material and map it back to the planner's known-failure coverage.
8. Run ESLint, when the tested repository provides it, on only the files the task changed, with the bundled `scripts/eslint_changed_files.py`, and record its result in the ledger's `eslint` object, as the guide's section 17 defines. Record an ESLint run that already passed against the current head over those files as `already-verified` instead of running it again. This check is the tester's own: it never adds, replaces, or proves a planner case.
9. Perform required cleanup/reset. A cleanup failure prevents a clean `passed` verdict even when assertions passed.
10. Revalidate the target/change identity again before the final verdict. If it changed during testing, preserve executed evidence as historical but return a re-plan requirement rather than a pass.
11. Return the structured implementation-test result and only the specialized handoffs required by observed failures or blockers.

## Failure routing

Do not fix source from this skill.

- Production/application defect -> `bug-fixer` for a defect/regression, otherwise `task-resolver` for scoped implementation work.
- ESLint error on a line the task changed -> the same implementation owner, `bug-fixer` when the task fixes a defect, otherwise `task-resolver`. A formatting finding, as the guide's section 17 defines it, gets no route: report it as non-blocking.
- Missing, stale, brittle, or incorrect durable test/fixture/mock/harness coverage -> the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root.
- GitHub Actions workflow/check failure or pending check -> no route and no case outcome: a check is never required evidence and never blocks a verdict, under the CI rule of Agent Context `.agents/preferences.md`; report it with its evidence as a non-blocking required action. `gh-fix-ci` runs only when the user asks to repair CI.
- Interrupted development execution or recoverable workflow/tooling state failure -> the interruption recovery of Agent Context `docs/evidence-store.md`.
- External permission, credential, unavailable service, hardware, or platform limitation -> keep the case blocked and report the exact dependency rather than misrouting it as a code defect.

Any material implementation or durable test-source mutation after the planner handoff invalidates the current testing completion path. Return to `test-planner` for a fresh handoff before `implementation-tester` resumes final validation. An end-to-end test written in the dedicated end-to-end repository under the guide's section 15 is the exception: it changes no source of the tested target, so the handoff stays current.

## Verdict contract

Return exactly one overall status:

- `passed` — planner status is `ready`; every required planner case is either current already-verified evidence or executed with sufficient passing evidence; no required case is blocked; required cleanup succeeded; the changed-file ESLint check passed with evidence, found only formatting findings, was already verified, or found no ESLint or no lintable changed file; final freshness checks match the tested change.
- `failed` — at least one executed required case demonstrates that the implementation violates its expected behavior or reproduces a forbidden regression on the tested change, or ESLint reports an error (not a warning, not a formatting finding) on a line the task changed.
- `partial` — useful required cases executed, but one or more required cases remain unexecuted/blocked, planner status is `partial`, cleanup is incomplete, evidence is insufficient, or the changed-file ESLint check did not complete, is not recorded, or has no evidence for a pass or for formatting findings only; no observed implementation failure justifies `failed`.
- `blocked` — safe execution cannot reliably begin or continue because the handoff/target is stale or invalid, essential prerequisites are unavailable, or planner status/evidence is too incomplete to execute meaningfully.

Never convert a planner `partial` or `blocked` state into `passed` without a fresh planner handoff that resolves the missing coverage evidence.

With the Agent Context checkout, its `scripts/compute_test_verdict.py --handoff <handoff.json> --ledger <ledger.json>` computes this status from the handoff and the test ledger in JSON; the guide's section 11 and the script's help describe the ledger.

## Output contract

Return:

- resolved run and target identity;
- planner handoff identity and freshness result;
- executor assignment summary;
- per-case `test_ledger` with evidence and cleanup state;
- known-failure/error-code verification;
- interaction-group results;
- failed cases and classified failure handoffs;
- blocked/unexecuted cases and exact blockers;
- the changed-file ESLint result;
- overall cleanup/reset status;
- final change-identity freshness result;
- `implementation_test_result` with `tester_status` and the evidence needed by downstream mutation/finalization workflows.

Do not create any other persistent test-results document to satisfy this output contract. Return the structured result for the active workflow and final immutable run evidence.

## Evidence publication

When the user asked for the test-evidence Jira comment, or under `trusted` when the task changed end-to-end tests and Jira is reachable (`test-evidence-publisher`'s "Automatic invocation"), hand the `implementation_test_result` to `test-evidence-publisher` once the verdict is final, whatever its status, as the guide's section 16 defines; never ask the user before that hand-off or the post. That skill owns the comment, which reports only the end-to-end results of its local evidence run, that run, and the comment's screenshots and videos; this skill never posts it itself. Inside a `task-delivery-controller` delivery, return the result without that hand-off: the controller invokes `test-evidence-publisher` itself, once, at the final head.

## Boundaries

- Do not create or modify production code, test code, fixtures, factories, mocks, harnesses, dependencies, workflows, or configuration source.
- Do not commit, push, publish branches, create PRs, or mutate Jira/PR comments, labels, assignees, milestones, review state, or repository settings. The exception is the end-to-end test publication of the guide's section 15; the test-evidence Jira comment belongs to `test-evidence-publisher`.
- Do not replace `test-planner`; preserve its case surface and rerun it after material implementation changes.
- Do not treat existing CI or test-suite success as proof for a planner case unless the evidence materially covers that case's preconditions and expected result.
- Do not test on the shared test server except by running an end-to-end test that already exists in the dedicated end-to-end repository, and do not rerun a build, compile, type-check, lint, bundle, or package step that already passed against the current head; `test-planner`'s `Excluded test types` defines both limits. Such an already-passed build, compile, bundle, or package step may run again only as an execution prerequisite, when a remaining case needs built output of the current head that its execution environment lacks; never record that rerun as a test result or as evidence for a case. An ESLint run that already passed against the current head over the files the task changed is the changed-file ESLint check's `already-verified` evidence.
- Do not stop or replace another workspace's Docker stack, except the `docker_shared_stack.py workspace-stop` of a free stack that the Docker stack workspace procedure's standing rule allows. Do not run a stack installer that a repository rule refuses or whose default answer can stop other stacks without a terminal, and never answer its `Switch`. When neither that procedure nor the repository context gives a route to a stack, the missing or conflicting stack is an environment blocker that you report ("Test stacks: protect other workspaces'" of `docs/test-authoring.md`).
- Do not invent commands, environments, credentials, data, database contents, test results, error codes, cleanup success, or executor availability.
- Apply the privacy rule of section 12 of `docs/development-workflows.md` in the verified Agent Context root to the returned ledger, which also holds no screenshots or videos.

## Skill maintenance

Durable changes to this skill: `.agents/skill-maintenance.md` (Agent Context) and `skill-updater`.
