# Implementation Testing Guide

## Reading table

Read the purpose and execution order below first. Load the modules required by each step before executing it; all applicable evidence, verdict and freshness gates remain mandatory.

| Sections | When to read | Reference |
| --- | --- | --- |
| 1–4 | Handoff, freshness, executor assignment and preflight | [handoff-and-executors.md](handoff-and-executors.md) |
| 5–7 | Test data, execution ordering and evidence | [execution-and-evidence.md](execution-and-evidence.md) |
| 8–14 | Failure classification, continuation, verdict and output | [failure-and-verdict.md](failure-and-verdict.md) |
| 15–16 | Dedicated E2E execution and evidence publication | [dedicated-e2e-and-publication.md](dedicated-e2e-and-publication.md) |
| 17–17 | Changed-file ESLint check | [changed-file-eslint.md](changed-file-eslint.md) |

## Purpose

Convert one current `implementation_tester_handoff` into executed evidence and a trustworthy implementation-test verdict. The planner owns what must be covered. The tester owns how each remaining case is executed, whether the evidence is sufficient, what failed, what remains blocked, and whether the tested implementation can be reported as validated.

## Execution order

Use **resolve -> revalidate -> assign -> prepare -> execute -> evidence -> lint -> clean up -> revalidate -> verdict**.

1. Resolve exact run, target, planner handoff, implementation plan, runtime profile, and routing.
2. Revalidate planner freshness requirements and target identity.
3. Assign every planner case to a verified executor/capability.
4. Verify prerequisites and cleanup/reset strategy.
5. Execute cases in dependency/risk order while preserving interaction groups.
6. Record evidence per planner case.
7. Classify failures and prepare specialized handoffs without editing source.
8. Run ESLint on only the files the task changed, when the repository provides it (section 17).
9. Clean up temporary state.
10. Revalidate the final tested change identity.
11. Apply the strict verdict gate and return `implementation_test_result`.
