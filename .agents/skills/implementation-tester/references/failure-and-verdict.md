# Failure classification, continuation, verdict and output

## Contents

- 8. Known failures and exact error codes
- 9. Failure classification and handoff
- `product-defect`
- `test-infrastructure`
- `ci-workflow`
- `execution-environment`
- `external-dependency`
- `lint`
- Mixed failures
- 10. Continuing after failures
- Variants of a grouped case
- 11. Verdict gate
- `passed`
- `failed`
- `partial`
- `blocked`
- 12. Final freshness check
- 13. `implementation_test_result`
- 14. Representative scenarios
- All required cases pass
- Green unit suite but uncovered planner case
- Product regression
- No local executor available
- Head changes during testing
- Cleanup failure

## 8. Known failures and exact error codes

For every planner `known_failures` item, require evidence for the mapped cases.

Confirm as applicable:

1. exact reproduction no longer fails on the corrected path;
2. expected corrected result is observed;
3. neighboring/boundary variants behave correctly;
4. recovery/retry succeeds when required;
5. the forbidden error code/message does not reappear on fixed paths;
6. legitimate paths that should still return the same error continue to do so.

Do not reduce this to a string search. The tester must prove the behavior associated with the code/message.

## 9. Failure classification and handoff

Classify an observed failure before routing it.

### `product-defect`

Use when the tested implementation violates the planner case's expected behavior under valid preconditions.

Handoff evidence should include case ID, exact tested change identity, minimal reproduction, expected vs observed behavior, relevant error code/message, environment/data state, and cleanup status. Route to `bug-fixer` for a defect/regression or `task-resolver` for other scoped implementation work.

### `test-infrastructure`

Use when product behavior cannot be established because required automated tests, fixtures, factories, mocks, harnesses, or durable test setup are missing/broken. Route durable test-source work to the applicable test writer selected by `docs/test-authoring.md` in the verified Agent Context root.

### `ci-workflow`

Use when a GitHub Actions check/workflow itself is failing, pending, or misconfigured. It never fails, blocks, or holds a case or the verdict, under the CI rule of Agent Context `.agents/preferences.md`: report it with its evidence as a non-blocking required action, and route it to `gh-fix-ci` only when the user asks to repair CI.

### `execution-environment`

Use for local runtime/service/database/tooling failures that do not prove a product defect. Apply the interruption recovery of Agent Context `docs/evidence-store.md` only when the failure is an interrupted execution. Otherwise keep the affected case blocked with the exact environmental dependency.

### `external-dependency`

Use for unavailable credentials, permissions, hardware, external service, customer environment, or platform capability. Keep blocked; do not claim an internal code defect. Missing test data, records or configuration are `test-infrastructure`, never this class or `execution-environment`; the blocker names the seeding approaches tried ("Missing test data: seed, then test" of `docs/test-authoring.md`).

### `lint`

Use when the changed-file ESLint check of section 17 has the status `failed`: an error that is not a formatting finding, on a line the task changed. A formatting finding never gets this class or a route; report it as section 17 defines. Handoff evidence names the tested change identity, the ESLint version and the directory it ran from, and each error's file, line, rule, and message. Route to the task's implementation owner: `bug-fixer` when the task fixes a defect, otherwise `task-resolver`. It is not a `product-defect` and never fails a planner case.

### Mixed failures

If a case exposes both a product defect and a cleanup/environment failure, record both. The overall tester status remains `failed` because product behavior failed, while cleanup/environment remediation remains a separate blocker/risk.

## 10. Continuing after failures

A failed case does not automatically stop every test.

Continue independent safe cases when doing so:

- improves defect localization;
- confirms unaffected interaction surfaces;
- does not rely on corrupted state;
- does not create avoidable external side effects.

Stop dependent cases when their prerequisite behavior failed or their shared environment is no longer trustworthy. Mark them blocked/not-executed with the failed prerequisite.

Do not route a fix and then continue claiming the old planner handoff still covers the modified source. After any durable mutation, return to `test-planner`.

### Variants of a grouped case

The continue-or-stop rule above applies inside a grouped case too. After a variant fails, continue with the case's later variants whenever the state still allows it, restoring it first when a step can do so safely. When the state no longer allows a later variant, stop the case and record each remaining variant as `not-reached` with the failed variant or condition that prevented it. Never report an unreached variant as passed, and never drop it from `variant_results`.

## 11. Verdict gate

Evaluate the current planner handoff and ledger together.

With the Agent Context checkout available and the handoff and ledger in JSON, run its `scripts/compute_test_verdict.py --handoff <handoff.json> --ledger <ledger.json>`. The ledger names the full head SHA or range of full SHAs the cases exercised and the one resolved again before the verdict, the cleanup status, and each case's outcome with its evidence; the script's help gives its exact shape. It applies this gate and the identity comparison of section 12, and lists every reason a stronger verdict is not justified. It does not judge evidence: record each case's outcome in the ledger first, with `failed` only for an implementation failure, `blocked` for a case the environment, permissions, or data stopped, and `insufficient` for evidence that does not prove the expected result. The ledger's `eslint` object records the check of section 17; a ledger without it yields at most `partial`.

### `passed`

Require all of the following:

- `planner_status == ready`;
- every required planner case is covered by current `already_verified` evidence or a `passed` ledger entry;
- no planner-blocked required case remains blocked;
- all known-failure/error-code mappings have sufficient evidence;
- all required interaction groups are complete;
- required environment/data variants are covered;
- all required cleanup/reset operations succeeded;
- the changed-file ESLint check (section 17) is `passed` with evidence, `formatting-only` with evidence, `already-verified` with evidence, `not-available`, or `no-files`;
- final target/change identity equals the valid planned/tested identity;
- no material evidence gap remains.

Zero new executions may still result in `passed` only when the planner is `ready`, every required case was already verified with current materially equivalent evidence, freshness revalidation succeeds, and no blocked coverage remains.

### `failed`

Use when at least one required executed case establishes a product/application behavior failure or forbidden regression on the current tested change, or when the changed-file ESLint check has the status `failed`. The status `formatting-only` never gives this verdict.

Do not downgrade a real product failure to `partial` merely because other cases remain blocked.

### `partial`

Use when useful testing occurred but completion cannot be claimed because, for example:

- planner status is `partial`;
- one or more required cases are blocked/not executed;
- evidence is insufficient for one or more cases;
- required cleanup did not complete;
- the changed-file ESLint check did not complete, is not recorded, or claims a pass or only formatting findings without evidence;
- an external/manual case remains pending;
- test infrastructure is missing but no product failure was proven.

### `blocked`

Use when reliable testing cannot meaningfully begin or continue because, for example:

- handoff identity is invalid or missing;
- target/change identity moved materially and requires re-planning;
- planner status is `blocked` with no independently executable trustworthy scope;
- essential environment/permission/data prerequisites are unavailable;
- executor capability required for the entire remaining surface does not exist.

## 12. Final freshness check

Immediately before returning the verdict:

1. re-resolve the target/head/change identity required by the planner;
2. verify no behavior-affecting source changed during testing;
3. verify environment/data evidence remains attributable to the executed cases;
4. verify cleanup state;
5. downgrade from `passed` to `blocked`/`partial` as appropriate if any final proof is stale or incomplete.

Never report `passed` against a superseded head.

## 13. `implementation_test_result`

Return this logical object in prose or structured data appropriate to the caller:

- `run_id` — exact mutation run;
- `target` — repository plus PR/branch/task identity;
- `planner_change_identity` — change identity from the consumed planner handoff;
- `tested_change_identity` — identity actually exercised;
- `final_change_identity` — identity verified immediately before verdict;
- `planner_status` — consumed planner status;
- `tester_status` — `passed`, `failed`, `partial`, or `blocked`;
- `test_ledger` — one entry per required remaining planner case;
- `already_verified_evidence` — planner exclusions accepted after required freshness checks;
- `known_failure_results` — exact failure/error-code mappings and case outcomes;
- `interaction_group_results` — required sequences/concurrency outcomes;
- `environment_results` — executor/runtime prerequisites and observed environment evidence;
- `data_results` — setup/reset/fake/mock/seed execution evidence;
- `cleanup_status` — global and per-group cleanup result;
- `eslint_result` — the changed-file ESLint check of section 17: status, ESLint version and directories, linted and skipped files with their reasons, error, formatting error, and warning counts, the errors, and the formatting findings as non-blocking;
- `failed_cases` — product-defect case IDs and concise evidence;
- `blocked_cases` — unresolved required case IDs and exact blockers;
- `handoffs` — specialized downstream owner plus the minimal evidence needed, if any;
- `freshness_status` — planner/test/final identity checks;
- `completion_limitations` — exact reasons a stronger status is not justified.

## 14. Representative scenarios

### All required cases pass

Planner is `ready`, current head matches, a local agent executes local unit/SQL cases with assertions, the local agent's authorized GitHub integration reads current CI evidence as non-blocking information, interaction cases pass, cleanup succeeds, and final head matches. Return `passed`.

### Green unit suite but uncovered planner case

A local agent reports all unit tests green, but a planner case requires a persistence/reload sequence not asserted by the suite. Keep that case unexecuted/blocked; final status is `partial`, not `passed`.

### Product regression

A mapped case reproduces the old forbidden error on the current head. Record exact code/message and expected/observed behavior, classify `product-defect`, return `failed`, and prepare a bug/task implementation handoff. Any later source fix requires a new planner handoff.

### No local executor available

PR/CI evidence can be verified but required SQL/local runtime cases remain. Mark those cases blocked and return `partial` when useful independent evidence was gathered, or `blocked` when no meaningful required case can execute. Never invent a local-agent result.

### Head changes during testing

Some cases passed, then the branch receives a material implementation commit. Preserve ledger entries as historical evidence, stop final completion, return `blocked` with a required `test-planner` rerun for the new change identity.

### Cleanup failure

All assertions pass but temporary DB rows or files cannot be cleaned safely. Record cleanup failure and return `partial` unless the cleanup problem also reveals a product defect. Do not report a clean pass.
