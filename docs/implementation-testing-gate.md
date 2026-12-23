# Post-implementation testing gate

## Mandatory gate

1. Once `test-planner` returns `implementation_tester_handoff`, invoke `implementation-tester` (`implementation-testing` route) before validation counts as complete.
2. Pass the handoff unchanged with verified target/runtime contexts; never silently drop, rename, weaken or reinterpret planner case IDs.
3. Local-agent profiles, `chatgpt-local` included: the local execution owns coordination, accounting and verdict, plus local commands, builds, database/runtime checks, services and temporary test data when its verified runtime exposes them.
4. A case needing an unavailable capability stays blocked; test data, records or configuration that seeding can supply are never such a capability ([missing test data](test-authoring.md#missing-test-data-seed-then-test)). Source inspection or a generic green CI/build never replaces a case it does not prove.
5. Keep per-case evidence, known-failure/error-code mappings, interaction results, setup/data state and cleanup status; return `passed`, `failed`, `partial` or `blocked`.
6. `passed` requires a `ready` handoff, sufficient current evidence for every required case, no blocked required coverage, successful cleanup and fresh target/change identity.
7. A material implementation or durable test-source change after the handoff or during testing: return to `test-planner` for a fresh handoff. Exception: an end-to-end test `e2e-test-writer` writes or repairs in a dedicated end-to-end repository under the dedicated end-to-end repository rule keeps the handoff current.

## Failure routing

`implementation-tester` is execution-only and does not fix source. Production defects go to `bug-fixer`/`task-resolver`, durable test gaps to the writer of [test specialty ownership](test-authoring.md) (planner only for missing or amended contracts), GitHub Actions results are non-blocking reports ([CI rule](../.agents/preferences.md#development-orientation)), routed to `gh-fix-ci` only on a CI repair request, interrupted executions to [interruption recovery](evidence-store.md#interruption-recovery); external limits stay blockers. After a delegated durable mutation, rerun `test-planner` then the tester (item 7's exception aside).

A target under a planning exception of [`test-planning-gate.md`](test-planning-gate.md) has no automatic gate run; repository-native validation remains, and an explicit plan request runs the gate only if the user also asks to run the tests. The tester's own steps never retrigger the gate; others do only if they changed target behavior.
