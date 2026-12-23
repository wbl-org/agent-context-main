---
name: e2e-test-planner
description: Specify cases and observable expected results for browser journeys in the running application, including Playwright or repository-native browser E2E and dedicated E2E-repository web UI coverage. Use for e2e test planning, missing coverage, repair-contract analysis or change-scoped case review.
compatibility: Requires the exact target repository and inherited verified Agent Context references. Mutations require a writable workspace and current implementation plan; unavailable runtime validation remains explicit.
---

# E2E Test Planner

## Shared contract

Read `docs/test-authoring.md` in the verified Agent Context root and its applicable common references through the inherited verified Agent Context root. The shared boundary table, modes, context reuse, contract amendments, failure handoffs and gate rules are authoritative; do not duplicate them or bootstrap another workspace.

## Specialty

This skill is one of the E2E pair. Read and apply "E2E pair" under "Specialty rules" of `docs/test-authoring.md`: it owns the pair's boundary and the browser runner, isolation and dedicated E2E test repository rules.

## Planning and review

1. Resolve the supplied target, operating mode and behavior delta from current repository evidence. Preserve explicit change selectors.
2. Read the existing runner, focused commands, nearby tests, fixtures and contracts. Identify only materially justified missing, failing, boundary and regression cases.
3. Specify stable case IDs, inputs/preconditions, expected results and assertion targets; preserve every supplied case and variant. Name proposed tests, fixtures/mock boundaries, prerequisites and cleanup using the shared handoff template; data the environment lacks gets planned seeding and teardown, never a case blocked for that data alone ("Missing test data: seed, then test" of `docs/test-authoring.md`).
4. Validate the contract with `python scripts/validate_test_authoring_handoff.py <contract>` from that root. Unresolved behavior stays partial/blocked. Existing explicit contracts can be reused unchanged.
5. Hand the contract to `e2e-test-writer` only when test implementation/repair is requested. Read-only case/coverage review reports findings without editing or creating mutation bookkeeping.

## Boundaries

Do not edit tests or production code, run remaining tests, issue the implementation verdict or replace `implementation-planner` or the post-implementation `test-planner` gate. Changes to expected behavior require an explicit evidence-backed amendment; do not infer the oracle from what happens to pass.
