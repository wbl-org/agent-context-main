# Validation and output

## Run targeted validation

After saving test changes:

1. Run the narrowest repository command for the exact changed file or case. Exception: an end-to-end test of the change runs only at its approved head ("E2E tests: publish, review, then run" in `test-authoring.md`); until then, validate it statically.
2. Run the affected package, area, or suite only when repository rules, risk, or the user's request justify it.
3. Run relevant type, lint, build, database, browser, or coverage checks only when they validate the changed tests or test support.
4. Inspect exit status and complete relevant output; do not infer success from partial logs.
5. Remove temporary recordings, screenshots, databases, fixtures, caches, debug changes, and generated files created only for validation.

If the repository-native runner fails before loading tests because an installed command shim, dependency set, or runner configuration is inconsistent, report that harness as blocked. An alternate already-installed runner or compiler may provide additional targeted evidence only when it changes no dependency or repository configuration and exercises the same changed behavior; report the alternate result separately from the blocked canonical command.

When execution is unavailable, report the exact missing dependency, service, permission, database, browser, runtime, or command and provide the repository-native command that remains to run.

## Verify the saved change

Before reporting:

- reopen every changed file from the verified workspace;
- compare the final state with the baseline or starting diff;
- confirm only intended test and test-support files changed;
- confirm no temporary, generated, cache, debug, or unrelated files remain;
- confirm assertions verify the intended behavior rather than merely execute lines;
- confirm no assertion was weakened and no new framework or dependency was introduced;
- recheck the target ref or workspace state when concurrent changes are possible.

With the Agent Context checkout available, its `scripts/check_diff_scope.py --repository <workspace> --allow <intended path or glob>` (repeat `--allow`) checks the intended paths and leftover temporary files, and reports changes that only touch whitespace, line endings, or a file mode. Changes already present in the baseline also appear; compare them with the baseline instead of reverting them.

## Result statuses

Use precise statuses:

- **Passed** - the command ran and succeeded.
- **Failed** - the command ran and returned a relevant failure.
- **Blocked** - the command could not run because a required capability was unavailable.
- **Not run** - the command was outside the necessary or authorized validation scope.
- **Unrelated failure** - the command exposed a verified pre-existing or out-of-scope problem that does not invalidate the targeted result.

Do not describe a suite, build, lint check, type check, or CI job as passing based only on a narrower command.

## Final report

A writer includes the consumed planner contract identity and every case ID mapped to saved tests or an explicit blocker. Narrow authoring checks are evidence for the parent; final implementation verdicts remain with `implementation-tester`.

For implementation or repair, report:

- repository target and exact coverage scope;
- documentation and test infrastructure read;
- test and test-support files changed;
- behaviors and regression cases covered;
- commands actually run and their statuses;
- any production defect or testability change delegated to another skill;
- remaining blockers, gaps, assumptions, or unavailable validation;
- when this skill owns the task, the post-implementation `test-planner` gate ran, and required human-executed coverage (`automation: manual`) remains outstanding at delivery time, the refreshed manual plan's link, its matching keyword companion's link, and its current case titles under item 6 of `docs/test-planning-gate.md`; omit this section when no required manual case or variant remains and report outstanding nonmanual coverage separately in the validation results; explicit human-executed plan requests retain their requested scope under that item;
- that commit or publication remains with the parent workflow or `yeet`.

For review, report:

- target and scope;
- repository conventions and documentation checked;
- findings ordered by severity with concrete locations and consequences;
- missing or recommended cases separated from correctness defects;
- validation or command coverage that was and was not verified.

## Completion gates

Do not report completion until:

- the exact target and scope were validated;
- edit modes used a verified workspace and current implementation plan;
- applicable repository instructions, module documentation, nearby tests, and test configuration were read;
- the behavior delta and smallest reliable test layer were established;
- the smallest complete repository-native test change was saved;
- changed files were reopened and the final diff was inspected;
- targeted validation ran (static validation for an end-to-end test before its approved head) or its exact blocker was reported;
- temporary artifacts were removed;
- production changes, commits (except a controller-delegated local checkpoint), pushes, and remote metadata were not performed by this skill;
- every claim matches observed evidence.
