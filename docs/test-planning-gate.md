# Post-implementation test-planning gate

Companion to `docs/development-workflows.md`.

## Mandatory gate

1. After the specialists finish the planned behavior changes, invoke `test-planner` before implementation testing.
2. Mandatory after an [executable-behavior change](development-workflows.md#post-implementation-regression-gate), except under the exceptions below.
3. Pass the run ID, implementation plan, task requirements, change evidence, prior validation, branch-test failures and error codes, interacting features, local runtime evidence and fake/mock/seed data.
4. `test-planner` derives the full remaining surface, subtracts only cases proven by current materially equivalent evidence, keeps blocked coverage explicit (never for test data that seeding can supply: [missing test data](test-authoring.md#missing-test-data-seed-then-test)), returns `implementation_tester_handoff`, and never claims exhaustive coverage with evidence missing.
5. Pass the exact handoff to `implementation-tester` (`implementation-testing` route), even with nothing left to run. When it marks a required case `automation: missing` (a durable automated test the task requires is absent or must change), first have the layer planner and writer that [test-authoring.md](test-authoring.md) selects write it, with the writer's targeted validation, then rerun `test-planner` per item 7 of the [testing gate](implementation-testing-gate.md) (a test of the dedicated end-to-end repository is left to `implementation-tester`, which writes it under that item's exception); a workflow running this gate, such as `task-delivery-controller`'s `test-author` stage, chains all of it without asking whether to plan, write or run tests.
6. Deliver only required checks still outstanding: subtract cases and variants proven by current equivalent evidence, tester runs included; keep the original handoff and history. For automatic delivery, while required `remaining` or `blocked` cases or variants requiring human execution (`automation: manual`) exist, refresh the manual plan from the latest output and results (no new planner pass unless implementation or coverage changed materially) in the format of the [manual test plan rules](route-rules.md#manual-test-plan), validate it and its keyword companion, and deliver both per its `Link delivery`. The report lists their links and numbered case titles in their own section, without handoff, evidence or exclusions. If no required manual coverage is outstanding: no plan, companion or titles; report validation results and outstanding nonmanual coverage separately. Explicit requests for a human-executed plan retain their requested scope. A task unable to run the gate states the blocker.
7. A material implementation change after the handoff requires a `test-planner` rerun on the new change identity before testing continues.
8. Specialist tests run during implementation only subtract cases; they never bypass this gate or the verdict.

## Exceptions

- Apply the [Agent Context exception](development-workflows.md#agent-context-exception) with its explicit-request and mixed-repository rules; item 6 owns delivery of a requested plan.
- A protected repository context returned for the exact target may exempt it from automatic planning (never inferred from a directory, similar name or other repository): skip automatic `test-planner`, plan delivery and so the tester gate, but still run and record repository-native validation, planning and review. Other targets keep both gates. An explicit test-plan request overrides it: deliver the item-6 plan; run its handoff only if test execution is also asked.
- Non-recursive: planner, tester, `implementation-planner`, `review-planner`, workspace setup, read-only review, prompts, publication, finalization and testing-only runs trigger it only if they changed target behavior.

`implementation-tester` owns execution, evidence, failure handoff, cleanup verification and the verdict; the planner never runs cases.
