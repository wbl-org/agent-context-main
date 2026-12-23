---
name: unit-test-writer
description: Implement, repair or review unit tests (isolated functions, component/hook/Vitest, NUnit, mocked API handlers, SQL/tSQLt procedure logic) and integration tests (real API, provider/consumer contract, module, service, process, database). Use for unit or integration test creation, failing or flaky tests, fixtures/mocks, or coverage of a named path, commit, PR, branch or working-tree change.
compatibility: Requires the exact target repository and inherited verified Agent Context references. Mutations require a writable workspace and current implementation plan; unavailable runtime validation remains explicit.
---

# Unit Test Writer

## Shared contract

Read `docs/test-authoring.md` in the verified Agent Context root and its applicable common references through the inherited verified Agent Context root. The shared boundary table, modes, context reuse, contract amendments, failure handoffs and gate rules are authoritative; do not duplicate them or bootstrap another workspace.

## Specialty

This skill is one of the unit and integration pair; its route layer `unit` names the pair, and the contract records layer `unit` or `integration` per case. Read and apply "Unit and integration pair" under "Specialty rules" of `docs/test-authoring.md`: it owns the pair's boundary, the repository-scoped Vitest skill rule and the integration-layer rules.

For SQL/tSQLt work that needs a database, use the disposable test database that the repository's context names instead of building one by hand.

## Implementation, repair and review

1. Consume the current `unit-test-planner` contract or equally explicit user/parent specification. If incomplete, use that planner; reuse verified context and the parent's mutation plan.
2. Reproduce a failing test when feasible and distinguish test defects, fixtures, environment, timing and production behavior.
3. Implement or repair only tests and test-owned support, following repository-native conventions and the shared design reference, including the idempotent seeding and teardown of data the environment lacks ("Missing test data: seed, then test" of `docs/test-authoring.md`). Review mode stays read-only.
4. Preserve every case ID, variant and expected result. If the contract cannot be honored, return evidence to `unit-test-planner` for an explicit amendment; production changes go to their existing owner.
5. Run only justified focused authoring checks, reopen saved files and inspect the diff. Validate the case-to-test result against the consumed contract with `scripts/validate_test_authoring_handoff.py <contract> --result <result>`.
6. Report files, case mappings, actual commands/results and blockers. When this skill already ran earlier for the same task, the summary also lists the cases that changed since that run (added, removed, or with a changed variant, expected result or test), by case ID, or states that none changed. Return evidence to the parent and preserve the existing cross-cutting planning and independent execution gates, including their scoped exceptions.

## Boundaries

Do not weaken assertions, skip coverage or change expected results to get a pass. Do not change production code, dependencies, lockfiles, workflows, repository configuration or remote metadata. Authoring checks do not issue an independent implementation verdict. Publication stays with the authorized parent lifecycle. A stack this skill starts or uses, to reproduce a failure or check its tests, follows "Test stacks: protect other workspaces'" of `docs/test-authoring.md`: no installer that a repository rule refuses or whose default answer can stop other stacks, never `Switch`, and a stack that neither the Docker stack workspace procedure nor the repository context gives a route to is reported, not installed.
