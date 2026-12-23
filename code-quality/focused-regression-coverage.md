# Focused regression coverage

- Category: testing
- Last observed: 2026-11-12
- Observation count: 71
- Distinct review targets: 68
- Scope: changed behavior with meaningful edge cases, regressions, normalization, state transitions, or data-contract risks

## Principle
Prefer focused regression tests that isolate one important behavior or edge case at a time and make the expected contract explicit.

## Review signals
- Several materially different behaviors are asserted in one broad test, making failures difficult to diagnose.
- A bug fix or risky normalization change has no test for the original reproduction and nearby boundary cases.
- Invalid, out-of-order, repeated, stale, empty, or failure-state inputs are part of the changed contract but remain untested.
- A changed database object or component ships without the framework test the repository requires for that path, or the test asserts on definition text or a conditional branch that can pass vacuously.
- A boundary of the changed behavior (time window edge, zero or empty value, lock or loading state, error status) has no dedicated regression case.

## Preferred direction
Add the smallest repository-approved tests that directly exercise the changed contract. Split unrelated assertions when focused tests make regressions easier to localize, while reusing setup only when that does not hide behavior.

## Validation
Verify the focused tests execute through the repository-approved runner or framework and fail for the targeted regression when the fix is removed or invalidated.

## Limits
Do not require new tests solely because this entry exists. Current repository rules, explicit requirements, and the verified regression risk determine severity and whether coverage is mandatory.
