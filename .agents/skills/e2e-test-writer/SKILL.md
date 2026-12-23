---
name: e2e-test-writer
description: Implement, repair or review tests and test-only support for browser journeys in the running application, including Playwright or repository-native browser E2E and dedicated E2E-repository web UI coverage. Use for e2e test creation, failing/flaky/brittle tests, fixtures/mocks, test review or coverage of a named path, last commit, PR, branch or working-tree change.
compatibility: Requires the exact target repository and inherited verified Agent Context references. Mutations require a writable workspace and current implementation plan; unavailable runtime validation remains explicit.
---

# E2E Test Writer

## Shared contract

Read `docs/test-authoring.md` in the verified Agent Context root and its applicable common references through the inherited verified Agent Context root. The shared boundary table, modes, context reuse, contract amendments, failure handoffs and gate rules are authoritative; do not duplicate them or bootstrap another workspace.

## Specialty

This skill is one of the E2E pair. Read and apply "E2E pair" under "Specialty rules" of `docs/test-authoring.md`: it owns the pair's boundary and the browser runner, isolation and dedicated E2E test repository rules.

## Implementation, repair and review

1. Consume the current `e2e-test-planner` contract or equally explicit user/parent specification. If incomplete, use that planner; reuse verified context and the parent's mutation plan.
2. Reproduce a failing test when feasible and distinguish test defects, fixtures, environment, timing and production behavior.
3. Implement or repair only tests and test-owned support, following repository-native conventions and the shared design reference, including the idempotent seeding and teardown of data the environment lacks ("Missing test data: seed, then test" of `docs/test-authoring.md`). Review mode stays read-only.
4. Preserve every case ID, variant and expected result. If the contract cannot be honored, return evidence to `e2e-test-planner` for an explicit amendment; production changes go to their existing owner.
5. Run only justified focused authoring checks, but never execute an end-to-end test of your change before it is published and approved ("E2E tests: publish, review, then run" in `docs/test-authoring.md`); reopen saved files and inspect the diff. Validate the case-to-test result against the consumed contract with `scripts/validate_test_authoring_handoff.py <contract> --result <result>`.
6. Report files, case mappings, actual commands/results and blockers. When this skill already ran earlier for the same task, the summary also lists the cases that changed since that run (added, removed, or with a changed variant, expected result or test), by case ID, or states that none changed. Return evidence to the parent and preserve the existing cross-cutting planning and independent execution gates, including their scoped exceptions. Under `trusted`, a changed end-to-end test also triggers `test-evidence-publisher`'s "Automatic invocation" rule, which the task's top-level workflow makes once at its final, approved head.

## Boundaries

Do not weaken assertions, skip coverage or change expected results to get a pass. Do not change production code, dependencies, lockfiles, workflows, repository configuration or remote metadata. Authoring checks do not issue an independent implementation verdict. Publication stays with the authorized parent lifecycle. A stack this skill starts or uses, to reproduce a failure or check its tests, follows "Test stacks: protect other workspaces'" of `docs/test-authoring.md`: no installer that a repository rule refuses or whose default answer can stop other stacks, never `Switch`, and a stack that neither the Docker stack workspace procedure nor the repository context gives a route to is reported, not installed.
